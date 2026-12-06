import os
from contextlib import contextmanager
from functools import wraps

import pymysql
import pymysql.cursors
from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")

# Connection settings. For Cloud SQL, either use the instance's public IP
# (with your IP authorized) or run the Cloud SQL Auth Proxy and keep
# DB_HOST=127.0.0.1.
DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", "3306")),
    "user": os.environ.get("DB_USER", "root"),
    "password": os.environ.get("DB_PASSWORD", ""),
    "database": os.environ.get("DB_NAME", "connectsafe"),
    "cursorclass": pymysql.cursors.DictCursor,
    "autocommit": False,
}

# Fallback when not logged in (Users table seed / local testing).
DEFAULT_USER_ID = int(os.environ.get("CURRENT_USER_ID", "1"))


@contextmanager
def db():
    conn = pymysql.connect(**DB_CONFIG)
    try:
        yield conn
    finally:
        conn.close()


def fetch_all(sql, params=None):
    with db() as conn, conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def fetch_one(sql, params=None):
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def execute(sql, params=None):
    with db() as conn, conn.cursor() as cur:
        n = cur.execute(sql, params or ())
        conn.commit()
        return n


def current_user_id():
    return session.get("user_id") or DEFAULT_USER_ID


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return fetch_one(
        "SELECT user_id, username, email FROM Users WHERE user_id = %s", (uid,)
    )


@app.context_processor
def inject_globals():
    return {"current_user": current_user()}


# ---------------------------------------------------------------- queries

# Advanced Query 1 from advanced_queries.sql, with 'ORD' replaced by %(hub)s.
Q_DELAY_BY_CARRIER = """
SELECT c.carrier_code,
       c.carrier_name,
       a.mct_domestic,
       p.flights,
       ROUND(p.avg_delay, 1) AS avg_delay,
       p.p80_delay,
       p.p80_delay + a.mct_domestic AS min_layover_min
FROM (
    SELECT q.carrier_code, q.flights, q.avg_delay, MIN(q.arr_delay) AS p80_delay
    FROM (
        SELECT d1.carrier_code, d1.arr_delay, tot.flights, tot.avg_delay
        FROM (SELECT carrier_code, arr_delay, COUNT(*) AS cnt
              FROM Flights
              WHERE dest = %(hub)s AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
              GROUP BY carrier_code, arr_delay) d1
            JOIN (SELECT carrier_code, arr_delay, COUNT(*) AS cnt
                  FROM Flights
                  WHERE dest = %(hub)s AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
                  GROUP BY carrier_code, arr_delay) d2
                ON d2.carrier_code = d1.carrier_code
               AND d2.arr_delay <= d1.arr_delay
            JOIN (SELECT carrier_code, COUNT(*) AS flights, AVG(arr_delay) AS avg_delay
                  FROM Flights
                  WHERE dest = %(hub)s AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
                  GROUP BY carrier_code) tot
                ON tot.carrier_code = d1.carrier_code
        GROUP BY d1.carrier_code, d1.arr_delay, tot.flights, tot.avg_delay
        HAVING SUM(d2.cnt) >= 0.8 * tot.flights
    ) q
    GROUP BY q.carrier_code, q.flights, q.avg_delay
) p
    JOIN Carriers c
        ON c.carrier_code = p.carrier_code
    JOIN Airports a
        ON a.iata_code = %(hub)s
ORDER BY p.p80_delay DESC, c.carrier_name
LIMIT 15
"""

# Advanced Query 2 variant: connect rates for all of a user's trips (shown by default).
Q_TRIP_RATES = """
SELECT x.trip_id, x.origin_code, x.hub_code, x.carrier_name, x.layover_min,
       x.allowed_delay_min, x.risk_percentile, x.safe_flights, x.route_flights,
       CASE
         WHEN x.route_flights = 0 THEN 0
         ELSE ROUND(100 * x.safe_flights / x.route_flights, 1)
       END AS pct_connect
FROM (
    SELECT t.trip_id, t.origin_code, t.hub_code, t.risk_percentile, c.carrier_name,
           TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure) AS layover_min,
           TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
               - a.mct_domestic - t.user_buffer_min AS allowed_delay_min,
           (SELECT COUNT(*)
            FROM Flights f1
            WHERE f1.origin = t.origin_code
              AND f1.dest = t.hub_code
              AND f1.carrier_code = t.carrier_code
              AND f1.cancelled = 0 AND f1.diverted = 0 AND f1.arr_delay IS NOT NULL) AS route_flights,
           (SELECT COUNT(*)
            FROM Flights f2
            WHERE f2.origin = t.origin_code
              AND f2.dest = t.hub_code
              AND f2.carrier_code = t.carrier_code
              AND f2.cancelled = 0 AND f2.diverted = 0 AND f2.arr_delay IS NOT NULL
              AND f2.arr_delay <= TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
                                  - a.mct_domestic - t.user_buffer_min) AS safe_flights
    FROM TrackedTrips t
        JOIN Airports a
            ON a.iata_code = t.hub_code
        JOIN Carriers c
            ON c.carrier_code = t.carrier_code
    WHERE t.user_id = %(uid)s
) x
ORDER BY pct_connect, x.trip_id
"""


def hubs():
    return fetch_all(
        "SELECT iata_code, airport_name FROM Airports WHERE is_hub = 1 ORDER BY iata_code"
    )


def carriers():
    return fetch_all("SELECT carrier_code, carrier_name FROM Carriers ORDER BY carrier_name")


# ---------------------------------------------------------------- auth

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if session.get("user_id"):
        return redirect(url_for("trips"))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""
        if not username or not email or not password:
            flash("Username, email, and password are required.", "error")
        elif len(username) < 3:
            flash("Username must be at least 3 characters.", "error")
        elif len(password) < 6:
            flash("Password must be at least 6 characters.", "error")
        elif fetch_one("SELECT user_id FROM Users WHERE username = %s", (username,)):
            flash("That username is already taken.", "error")
        elif fetch_one("SELECT user_id FROM Users WHERE email = %s", (email,)):
            flash("That email is already registered.", "error")
        else:
            try:
                execute(
                    """INSERT INTO Users (username, email, password_hash)
                       VALUES (%s, %s, %s)""",
                    (username, email, generate_password_hash(password)),
                )
                user = fetch_one(
                    "SELECT user_id, username FROM Users WHERE username = %s", (username,)
                )
                session["user_id"] = user["user_id"]
                session["username"] = user["username"]
                flash(f"Welcome, {user['username']}!", "success")
                return redirect(url_for("trips"))
            except pymysql.err.MySQLError as e:
                flash(f"Could not create account: {e.args[-1]}", "error")
    return render_template("signup.html", active="signup")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("trips"))
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        user = fetch_one(
            "SELECT user_id, username, password_hash FROM Users WHERE username = %s",
            (username,),
        )
        if not user or not check_password_hash(user["password_hash"], password):
            flash("Invalid username or password.", "error")
        else:
            session["user_id"] = user["user_id"]
            session["username"] = user["username"]
            flash(f"Logged in as {user['username']}.", "success")
            nxt = request.args.get("next") or url_for("trips")
            if not nxt.startswith("/"):
                nxt = url_for("trips")
            return redirect(nxt)
    return render_template("login.html", active="login")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("Logged out.", "info")
    return redirect(url_for("login"))


# ---------------------------------------------------------------- lookup / search

@app.route("/")
def index():
    return redirect(url_for("lookup"))


@app.route("/lookup")
def lookup():
    hub_list = hubs()
    carrier_list = carriers()
    hub = (request.args.get("hub") or "").upper().strip()
    carrier = (request.args.get("carrier") or "").strip()
    results, selected = None, None
    uid = current_user_id()

    if hub:
        if hub not in {h["iata_code"] for h in hub_list}:
            flash(f"{hub} is not a known transfer hub.", "error")
        else:
            results = fetch_all(Q_DELAY_BY_CARRIER, {"hub": hub})
            if carrier:
                selected = next((r for r in results if r["carrier_code"] == carrier), None)
                if selected:
                    execute(
                        """INSERT INTO RecentLookups (user_id, airport_code, carrier_code, last_lookup_at)
                           VALUES (%s, %s, %s, NOW())
                           ON DUPLICATE KEY UPDATE last_lookup_at = NOW()""",
                        (uid, hub, carrier),
                    )
                else:
                    flash("No completed flights for that carrier into this hub "
                          "(or it is outside the top 15 by P80 delay).", "info")

    recent = fetch_all(
        """SELECT r.airport_code, r.carrier_code, c.carrier_name, r.last_lookup_at
           FROM RecentLookups r JOIN Carriers c ON c.carrier_code = r.carrier_code
           WHERE r.user_id = %s ORDER BY r.last_lookup_at DESC LIMIT 5""",
        (uid,),
    )
    return render_template(
        "lookup.html", hubs=hub_list, carriers=carrier_list, hub=hub, carrier=carrier,
        results=results, selected=selected, recent=recent, active="lookup",
    )


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    airports, carriers_found = [], []
    if q:
        like = f"%{q}%"
        airports = fetch_all(
            """SELECT iata_code, airport_name, city, is_hub, mct_domestic
               FROM Airports
               WHERE iata_code LIKE %s OR airport_name LIKE %s OR city LIKE %s
               ORDER BY is_hub DESC, iata_code
               LIMIT 25""",
            (like, like, like),
        )
        carriers_found = fetch_all(
            """SELECT carrier_code, carrier_name
               FROM Carriers
               WHERE carrier_code LIKE %s OR carrier_name LIKE %s
               ORDER BY carrier_name
               LIMIT 25""",
            (like, like),
        )
    return render_template(
        "search.html", q=q, airports=airports, carriers=carriers_found, active="search"
    )


# ---------------------------------------------------------------- trips (CRUD)

def parse_trip_form(form):
    """Validate form input; returns (values dict, error string or None)."""
    v = {
        "origin_code": form.get("origin_code", "").upper().strip(),
        "hub_code": form.get("hub_code", "").upper().strip(),
        "carrier_code": form.get("carrier_code", "").strip(),
        "sched_arrival": form.get("sched_arrival", "").replace("T", " "),
        "next_departure": form.get("next_departure", "").replace("T", " "),
        "notes": form.get("notes", "").strip() or None,
    }
    try:
        v["user_buffer_min"] = int(form.get("user_buffer_min") or 0)
        v["risk_percentile"] = int(form.get("risk_percentile") or 80)
    except ValueError:
        return v, "Buffer and risk percentile must be whole numbers."
    if len(v["origin_code"]) != 3 or len(v["hub_code"]) != 3:
        return v, "Airport codes must be 3 letters."
    if not (v["carrier_code"] and v["sched_arrival"] and v["next_departure"]):
        return v, "Carrier, scheduled arrival and next departure are required."
    if v["origin_code"] == v["hub_code"]:
        return v, "Origin and hub must be different."
    if v["next_departure"] <= v["sched_arrival"]:
        return v, "Next departure must be after scheduled arrival."
    if v["user_buffer_min"] < 0:
        return v, "Buffer cannot be negative."
    if v["risk_percentile"] not in (80, 90):
        return v, "Risk percentile must be 80 or 90."
    if v["notes"] and len(v["notes"]) > 500:
        return v, "Notes are limited to 500 characters."
    return v, None


def call_proc(name, args=()):
    """Run a stored procedure and return all of its result sets (a list of row lists)."""
    marks = ", ".join(["%s"] * len(args))
    with db() as conn, conn.cursor() as cur:
        cur.execute(
            f"CALL {name}({marks})", args
        )  # name is a constant, never user input
        sets = []
        while True:
            if cur.description:
                sets.append(list(cur.fetchall()))
            if not cur.nextset():
                break
        conn.commit()
        return sets


def _risk_level(safe_flights, threshold, route_flights = 0):
    # pct = historical connect success % (higher = safer).
    # threshold = trip risk mode (80 or 90); warning band is 30pp below that.
    # 0 matching Flights → unknown (not scored as risk).
    if route_flights == 0:
        return "unknown"
    if safe_flights * 100 >= threshold * route_flights:
        return "ok"
    if safe_flights * 100 >= (threshold - 30) * route_flights:
        return "warning"
    return "risk"


def trip_rates(uid):
    """Connect rates and risk level per trip, via the stored procedure (read-only call)."""
    try:
        report, summary = call_proc("sp_assess_user_trips", (uid, 0))[:2]
        return report, summary
    except pymysql.err.MySQLError as e:
        if (
            e.args[0] != 1305
        ):  # 1305 = procedure does not exist; anything else is a real error
            raise
        # Procedure not migrated yet: use the plain query.
        report = fetch_all(Q_TRIP_RATES, {"uid": uid})
        for r in report:
            r["risk_level"] = (
                "unknown"
                if r["allowed_delay_min"] is None
                else _risk_level(
                    int(r["safe_flights"] or 0),
                    int(r["route_flights"] or 0),
                    int(r["risk_percentile"]),
                )
            )
        return report, []


@app.route("/trips")
def trips():
    uid = current_user_id()
    rows = fetch_all(
        """SELECT t.trip_id, t.origin_code, t.hub_code, t.carrier_code, c.carrier_name,
                  a.mct_domestic, t.sched_arrival, t.next_departure,
                  TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure) AS layover_min,
                  t.user_buffer_min, t.risk_percentile, t.notes
           FROM TrackedTrips t
               JOIN Airports a ON a.iata_code = t.hub_code
               JOIN Carriers c ON c.carrier_code = t.carrier_code
           WHERE t.user_id = %s
           ORDER BY t.next_departure DESC, t.trip_id DESC""",
        (uid,),
    )
    # Always compute connect rates (can be slow without Stage 3 indexes).
    risk_rates = {}
    at_risk = {}
    report, risk_summary = trip_rates(uid)          # Stage 4: procedure (or fallback query)
    for r in report:
        level = r["risk_level"]                      # Stage 4: level now comes from the procedure
        risk_rates[int(r["trip_id"])] = {
            "pct_connect": float(r["pct_connect"] or 0),
            "safe_flights": int(r["safe_flights"] or 0),
            "route_flights": int(r["route_flights"] or 0),
            "allowed_delay_min": int(r["allowed_delay_min"] or 0),
            "risk_level": level,
        }
        if level == "risk":
            at_risk[int(r["trip_id"])] = r
    # Populated by DB triggers on TrackedTrips insert/update when layover is too tight.
    alerts = []
    try:
        alerts = fetch_all(
            """SELECT alert_id, trip_id, allowed_delay_min, message, created_at
               FROM TripAlerts
               WHERE user_id = %s AND resolved = 0
               ORDER BY created_at DESC, alert_id DESC
               LIMIT 20""",
            (uid,),
        )
    except pymysql.err.ProgrammingError:
        # Table/trigger not migrated yet.
        alerts = []
    return render_template(
        "trips.html",
        trips=rows,
        at_risk=at_risk,
        risk_rates=risk_rates,
        risk_summary=risk_summary,  # Stage 4: per-level summary from the procedure
        alerts=alerts,
        hubs=hubs(),
        carriers=carriers(),
        active="trips",
    )


@app.route("/trips/create", methods=["POST"])
def trip_create():
    v, err = parse_trip_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("trips"))
    try:
        execute(
            """INSERT INTO TrackedTrips
               (user_id, origin_code, hub_code, carrier_code, sched_arrival, next_departure,
                user_buffer_min, risk_percentile, notes)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (current_user_id(), v["origin_code"], v["hub_code"], v["carrier_code"],
             v["sched_arrival"], v["next_departure"], v["user_buffer_min"],
             v["risk_percentile"], v["notes"]),
        )
        flash("Trip saved.", "success")
    except pymysql.err.MySQLError as e:
        flash(f"Could not save trip (check airport/carrier codes): {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.route("/trips/<int:trip_id>/update", methods=["POST"])
def trip_update(trip_id):
    v, err = parse_trip_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("trips"))
    try:
        n = execute(
            """UPDATE TrackedTrips
               SET origin_code=%s, hub_code=%s, carrier_code=%s, sched_arrival=%s,
                   next_departure=%s, user_buffer_min=%s, risk_percentile=%s, notes=%s
               WHERE trip_id=%s AND user_id=%s""",
            (v["origin_code"], v["hub_code"], v["carrier_code"], v["sched_arrival"],
             v["next_departure"], v["user_buffer_min"], v["risk_percentile"], v["notes"],
             trip_id, current_user_id()),
        )
        flash("Trip updated." if n else "No changes made.", "success" if n else "info")
    except pymysql.err.MySQLError as e:
        flash(f"Could not update trip: {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.route("/trips/<int:trip_id>/delete", methods=["POST"])
def trip_delete(trip_id):
    n = execute(
        "DELETE FROM TrackedTrips WHERE trip_id=%s AND user_id=%s",
        (trip_id, current_user_id()),
    )
    flash("Trip deleted." if n else "Trip not found.", "success" if n else "error")
    return redirect(url_for("trips"))


# ---- Stage 4: re-check route + transaction (extend layover) ----
@app.route("/trips/recheck", methods=["POST"])
def trips_recheck():
    """Re-assess all of the user's trips and sync TripAlerts (stored procedure, sync mode)."""
    uid = current_user_id()
    try:
        _, summary = call_proc("sp_assess_user_trips", (uid, 1))[:2]
    except pymysql.err.MySQLError as e:
        flash(f"Could not re-check trips: {e.args[-1]}", "error")
        return redirect(url_for("trips"))
    counts = {r["risk_level"]: int(r["trips"]) for r in summary}
    flash(
        f"Re-checked {sum(counts.values())} trips: {counts.get('risk', 0)} at risk, "
        f"{counts.get('warning', 0)} warning. Alerts updated.",
        "success",
    )
    return redirect(url_for("trips"))


# ---------------------------------------------------------------- transaction: fix a risky trip

MAX_EXTEND_MIN = 240  # never push the onward flight back by more than 4 hours
EXTEND_STEP_MIN = 5  # round the extra layover up to 5-minute steps


class TripTxnAbort(Exception):
    """A business rule failed: the transaction is rolled back and nothing changes."""


def _extend_layover_once(trip_id, uid):
    """Move a trip's next_departure later by the smallest amount that makes it meet its
    risk percentile. One transaction, all or nothing:
      1. lock the trip row and read its allowed delay          (join)
      2. compute the nearest-rank P80/P90 arrival delay        (window functions)
      3. resolve the trip's open alerts
      4. push next_departure back by the missing minutes
      5. re-read the saved trip and re-count safe flights; roll back if it is still short
    Isolation: REPEATABLE READ. Step 2 and step 5 read Flights twice and must see the same
    snapshot. SERIALIZABLE would turn those reads into shared-lock reads over hundreds of
    Flights rows for no benefit (Flights is read-only), and READ COMMITTED could show two
    different snapshots. The only row that needs a lock is the trip: FOR UPDATE OF t."""
    conn = pymysql.connect(**DB_CONFIG)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
            )  # before BEGIN
            conn.begin()

            cur.execute(
                """SELECT t.risk_percentile, t.carrier_code, t.origin_code, t.hub_code,
                          TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
                              - a.mct_domestic - t.user_buffer_min AS allowed_delay_min
                   FROM TrackedTrips t
                       JOIN Airports a ON a.iata_code = t.hub_code
                   WHERE t.trip_id = %s AND t.user_id = %s
                   FOR UPDATE OF t""",  # lock the trip only, not the shared Airports row
                (trip_id, uid),
            )
            trip = cur.fetchone()
            if trip is None:
                raise TripTxnAbort("Trip not found.")
            if trip["allowed_delay_min"] is None:
                raise TripTxnAbort("The hub has no minimum connection time on file.")
            pctl = int(trip["risk_percentile"])
            allowed = int(trip["allowed_delay_min"])

            cur.execute(
                """SELECT COUNT(*) AS route_flights,
                          MIN(CASE WHEN cum * 100 >= %s * total THEN arr_delay END) AS needed_delay
                   FROM (SELECT arr_delay,
                                COUNT(*) OVER (ORDER BY arr_delay
                                               RANGE BETWEEN UNBOUNDED PRECEDING
                                                         AND CURRENT ROW) AS cum,
                                COUNT(*) OVER () AS total
                         FROM Flights
                         WHERE origin = %s AND dest = %s AND carrier_code = %s
                           AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL) w""",
                (pctl, trip["origin_code"], trip["hub_code"], trip["carrier_code"]),
            )
            stats = cur.fetchone()
            if stats["route_flights"] == 0:
                raise TripTxnAbort(
                    "No completed flights on this route to base a suggestion on."
                )
            shortfall = int(stats["needed_delay"]) - allowed
            if shortfall <= 0:
                raise TripTxnAbort(
                    "This trip already meets its target; nothing to change."
                )
            extra = -(-shortfall // EXTEND_STEP_MIN) * EXTEND_STEP_MIN
            if extra > MAX_EXTEND_MIN:
                raise TripTxnAbort(
                    f"Meeting the {pctl}% target would need {extra} more minutes "
                    f"(limit {MAX_EXTEND_MIN}); trip left unchanged."
                )

            try:
                cur.execute(
                    "UPDATE TripAlerts SET resolved = 1 "
                    "WHERE trip_id = %s AND user_id = %s AND resolved = 0",
                    (trip_id, uid),
                )
            except pymysql.err.ProgrammingError:
                pass  # TripAlerts not migrated yet
            cur.execute(
                """UPDATE TrackedTrips SET next_departure = next_departure + INTERVAL %s MINUTE
                   WHERE trip_id = %s AND user_id = %s""",
                (extra, trip_id, uid),
            )

            cur.execute(
                """SELECT COUNT(*) AS route_flights,
                          COALESCE(SUM(f.arr_delay <= x.allowed_delay_min), 0) AS safe_flights
                   FROM (SELECT t.origin_code, t.hub_code, t.carrier_code,
                                TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
                                    - a.mct_domestic - t.user_buffer_min AS allowed_delay_min
                         FROM TrackedTrips t
                             JOIN Airports a ON a.iata_code = t.hub_code
                         WHERE t.trip_id = %s) x
                       JOIN Flights f
                           ON f.origin = x.origin_code AND f.dest = x.hub_code
                          AND f.carrier_code = x.carrier_code
                   WHERE f.cancelled = 0 AND f.diverted = 0 AND f.arr_delay IS NOT NULL""",
                (trip_id,),
            )
            chk = cur.fetchone()
            if int(chk["safe_flights"]) * 100 < pctl * int(chk["route_flights"]):
                raise TripTxnAbort("The change did not reach the target; rolled back.")

            conn.commit()
            return True, (
                f"Moved the onward departure {extra} min later; "
                f"this trip now meets its {pctl}% target."
            )
    except TripTxnAbort as e:
        conn.rollback()
        return False, str(e)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def extend_layover(trip_id, uid):
    """Returns (ok, message). A deadlock victim (MySQL error 1213) is retried, up to 3 attempts."""
    for attempt in range(3):
        try:
            return _extend_layover_once(trip_id, uid)
        except pymysql.err.OperationalError as e:
            if e.args[0] == 1213 and attempt < 2:
                continue
            raise
    raise RuntimeError(
        "unreachable"
    )  # every attempt returns or raises; this keeps type checkers happy


@app.route("/trips/<int:trip_id>/extend", methods=["POST"])
def trip_extend(trip_id):
    try:
        ok, msg = extend_layover(trip_id, current_user_id())
        flash(msg, "success" if ok else "info")
    except pymysql.err.MySQLError as e:
        flash(f"Could not update trip: {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.errorhandler(pymysql.err.OperationalError)
def db_unreachable(e):
    return render_template("error.html", message=str(e), active=""), 500


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", "5000")))
