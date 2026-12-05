import os
from contextlib import contextmanager
from datetime import datetime
from functools import wraps

import pymysql
import pymysql.cursors
from flask import Flask, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")

# MOCK_DB=1 serves local sample data so the UI can run without Cloud SQL.
MOCK_DB = os.environ.get("MOCK_DB", "").lower() in ("1", "true", "yes")

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", "3306")),
    "user": os.environ.get("DB_USER", "root"),
    "password": os.environ.get("DB_PASSWORD", ""),
    "database": os.environ.get("DB_NAME", "connectsafe"),
    "cursorclass": pymysql.cursors.DictCursor,
    "autocommit": False,
}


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


if MOCK_DB:
    import mock_store as _mock

    fetch_all = _mock.fetch_all
    execute = _mock.execute


def current_user_id():
    return session.get("user_id")


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    if MOCK_DB:
        return _mock.get_user(uid)
    row = fetch_one(
        "SELECT user_id, username, email FROM Users WHERE user_id = %s", (uid,)
    )
    return row


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


@app.context_processor
def inject_globals():
    return {"mock_db": MOCK_DB, "current_user": current_user()}


# ---------------------------------------------------------------- queries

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

Q_ROUTE_STATS = """
SELECT
  (SELECT COUNT(*) FROM Flights f1
   WHERE f1.origin = %s AND f1.dest = %s AND f1.carrier_code = %s
     AND f1.cancelled = 0 AND f1.diverted = 0 AND f1.arr_delay IS NOT NULL) AS route_flights,
  (SELECT COUNT(*) FROM Flights f2
   WHERE f2.origin = %s AND f2.dest = %s AND f2.carrier_code = %s
     AND f2.cancelled = 0 AND f2.diverted = 0 AND f2.arr_delay IS NOT NULL
     AND f2.arr_delay <= %s) AS safe_flights
"""

Q_HUB_CARRIER_AVG = """
SELECT CAST(ROUND(AVG(arr_delay)) AS SIGNED) AS hub_avg_delay
FROM Flights
WHERE dest = %s AND carrier_code = %s
  AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
"""


def hubs():
    if MOCK_DB:
        return _mock.hubs()
    return fetch_all(
        "SELECT iata_code, airport_name FROM Airports WHERE is_hub = 1 ORDER BY iata_code"
    )


def carriers():
    if MOCK_DB:
        return _mock.carriers()
    return fetch_all("SELECT carrier_code, carrier_name FROM Carriers ORDER BY carrier_name")


def call_assess_user_risk(uid):
    """CALL sp_assess_user_risk — or mock equivalent."""
    if MOCK_DB:
        return _mock.assess_user_risk(uid)
    with db() as conn, conn.cursor() as cur:
        cur.execute("CALL sp_assess_user_risk(%s)", (uid,))
        rows = cur.fetchall()
        conn.commit()
        return rows


def fetch_alerts(uid):
    if MOCK_DB:
        return _mock.fetch_alerts(uid)
    return fetch_all(
        """SELECT a.alert_id, a.trip_id, a.allowed_delay_min, a.message, a.created_at,
                  t.origin_code, t.hub_code
           FROM TripAlerts a
           JOIN TrackedTrips t ON t.trip_id = a.trip_id
           WHERE a.user_id = %s AND a.resolved = 0
           ORDER BY a.created_at DESC
           LIMIT 20""",
        (uid,),
    )


def _risk_level(pct, threshold):
    if pct < threshold:
        return "risk"
    if pct < threshold + 10:
        return "warning"
    return "ok"


def save_trip_with_assessment(uid, v, trip_id=None):
    """
    Transaction (REPEATABLE READ): write TrackedTrips, run two advanced queries,
    insert TripRiskSnapshots. Trigger may insert TripAlerts on the trip write.
    """
    if MOCK_DB:
        return _mock.save_trip_with_assessment(uid, v, trip_id)

    with db() as conn, conn.cursor() as cur:
        try:
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION")

            if trip_id is None:
                cur.execute(
                    """INSERT INTO TrackedTrips
                       (user_id, origin_code, hub_code, carrier_code, sched_arrival, next_departure,
                        user_buffer_min, risk_percentile, notes)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        uid,
                        v["origin_code"],
                        v["hub_code"],
                        v["carrier_code"],
                        v["sched_arrival"],
                        v["next_departure"],
                        v["user_buffer_min"],
                        v["risk_percentile"],
                        v["notes"],
                    ),
                )
                trip_id = cur.lastrowid
            else:
                cur.execute(
                    """UPDATE TrackedTrips
                       SET origin_code=%s, hub_code=%s, carrier_code=%s, sched_arrival=%s,
                           next_departure=%s, user_buffer_min=%s, risk_percentile=%s, notes=%s
                       WHERE trip_id=%s AND user_id=%s""",
                    (
                        v["origin_code"],
                        v["hub_code"],
                        v["carrier_code"],
                        v["sched_arrival"],
                        v["next_departure"],
                        v["user_buffer_min"],
                        v["risk_percentile"],
                        v["notes"],
                        trip_id,
                        uid,
                    ),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    return None, "Trip not found."

            cur.execute(
                "SELECT mct_domestic FROM Airports WHERE iata_code = %s", (v["hub_code"],)
            )
            airport = cur.fetchone()
            mct = int((airport or {}).get("mct_domestic") or 0)
            sched = datetime.strptime(v["sched_arrival"], "%Y-%m-%d %H:%M")
            nxt = datetime.strptime(v["next_departure"], "%Y-%m-%d %H:%M")
            layover = int((nxt - sched).total_seconds() // 60)
            allowed = layover - mct - v["user_buffer_min"]

            # Advanced query A: historical connect counts (correlated aggregate style).
            cur.execute(
                Q_ROUTE_STATS,
                (
                    v["origin_code"],
                    v["hub_code"],
                    v["carrier_code"],
                    v["origin_code"],
                    v["hub_code"],
                    v["carrier_code"],
                    allowed,
                ),
            )
            stats = cur.fetchone() or {"route_flights": 0, "safe_flights": 0}
            route_flights = int(stats["route_flights"] or 0)
            safe_flights = int(stats["safe_flights"] or 0)
            pct = round(100.0 * safe_flights / route_flights, 1) if route_flights else 0.0

            # Advanced query B: hub/carrier average delay (aggregation).
            cur.execute(Q_HUB_CARRIER_AVG, (v["hub_code"], v["carrier_code"]))
            avg_row = cur.fetchone() or {}
            hub_avg = avg_row.get("hub_avg_delay")
            recommended = max(
                0, int((hub_avg or 0) + mct - layover + v["user_buffer_min"])
            )
            level = _risk_level(pct, v["risk_percentile"])

            cur.execute(
                """INSERT INTO TripRiskSnapshots
                   (trip_id, user_id, layover_min, allowed_delay_min, route_flights, safe_flights,
                    pct_connect, hub_p80_delay, recommended_buffer_min, risk_level)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    trip_id,
                    uid,
                    layover,
                    allowed,
                    route_flights,
                    safe_flights,
                    pct,
                    hub_avg,
                    recommended,
                    level,
                ),
            )
            conn.commit()
            return {
                "trip_id": trip_id,
                "pct_connect": pct,
                "risk_level": level,
                "recommended_buffer_min": recommended,
                "allowed_delay_min": allowed,
            }, None
        except Exception as e:
            conn.rollback()
            raise e


# ---------------------------------------------------------------- auth

def _signup_user(username, email, password):
    username = (username or "").strip()
    email = (email or "").strip().lower()
    if not username or not email or not password:
        return None, "Username, email, and password are required."
    if len(username) < 3:
        return None, "Username must be at least 3 characters."
    if len(password) < 6:
        return None, "Password must be at least 6 characters."
    if MOCK_DB:
        return _mock.create_user(username, email, password)
    if fetch_one("SELECT user_id FROM Users WHERE username = %s", (username,)):
        return None, "That username is already taken."
    if fetch_one("SELECT user_id FROM Users WHERE email = %s", (email,)):
        return None, "That email is already registered."
    execute(
        """INSERT INTO Users (username, email, password_hash)
           VALUES (%s, %s, %s)""",
        (username, email, generate_password_hash(password)),
    )
    user = fetch_one(
        "SELECT user_id, username, email FROM Users WHERE username = %s", (username,)
    )
    return user, None


def _authenticate(username, password):
    if MOCK_DB:
        return _mock.authenticate(username, password)
    user = fetch_one(
        "SELECT user_id, username, email, password_hash FROM Users WHERE username = %s",
        ((username or "").strip(),),
    )
    if not user or not check_password_hash(user["password_hash"], password or ""):
        return None
    return user


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if session.get("user_id"):
        return redirect(url_for("trips"))
    if request.method == "POST":
        user, err = _signup_user(
            request.form.get("username"),
            request.form.get("email"),
            request.form.get("password"),
        )
        if err:
            flash(err, "error")
        else:
            session["user_id"] = user["user_id"]
            session["username"] = user["username"]
            flash(f"Welcome, {user['username']}!", "success")
            return redirect(url_for("trips"))
    return render_template("signup.html", active="signup")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("trips"))
    if request.method == "POST":
        user = _authenticate(request.form.get("username"), request.form.get("password"))
        if not user:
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


# ---------------------------------------------------------------- pages

@app.route("/")
def index():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    return redirect(url_for("lookup"))


def _match_hub(token, hub_list):
    t = token.strip()
    if not t:
        return None
    tu = t.upper()
    tl = t.lower()
    for h in hub_list:
        if h["iata_code"] == tu:
            return h["iata_code"]
    for h in hub_list:
        name = (h.get("airport_name") or "").lower()
        if tl in name or name in tl:
            return h["iata_code"]
    return None


def _match_carrier(token, carrier_list):
    t = token.strip()
    if not t:
        return None
    tu = t.upper()
    tl = t.lower()
    for c in carrier_list:
        if c["carrier_code"].upper() == tu:
            return c["carrier_code"]
    for c in carrier_list:
        name = (c.get("carrier_name") or "").lower()
        if tl in name or name in tl:
            return c["carrier_code"]
    return None


def resolve_lookup_keyword(q, hub_list, carrier_list, hub, carrier):
    """Fill empty hub/carrier from keyword tokens (e.g. 'ORD United', 'Chicago', 'AA')."""
    notes = []
    if not q:
        return hub, carrier, notes
    tokens = [t for t in q.replace(",", " ").split() if t]
    # Prefer whole-string match first for multi-word names like "American Airlines".
    if not hub:
        h = _match_hub(q, hub_list)
        if h:
            hub = h
            notes.append(f"Hub from keyword: {h}")
    if not carrier:
        c = _match_carrier(q, carrier_list)
        if c:
            carrier = c
            notes.append(f"Carrier from keyword: {c}")
    for tok in tokens:
        if not hub:
            h = _match_hub(tok, hub_list)
            if h:
                hub = h
                notes.append(f"Hub from keyword: {h}")
        if not carrier:
            c = _match_carrier(tok, carrier_list)
            if c:
                carrier = c
                notes.append(f"Carrier from keyword: {c}")
    if not hub and not carrier:
        notes.append(f'No hub/carrier matched “{q}”. Try a code like ORD or a name like United.')
    return hub, carrier, notes


@app.route("/lookup")
def lookup():
    hub_list = hubs()
    carrier_list = carriers()
    q = (request.args.get("q") or "").strip()
    hub = (request.args.get("hub") or "").upper().strip()
    carrier = (request.args.get("carrier") or "").strip()
    hub, carrier, q_notes = resolve_lookup_keyword(q, hub_list, carrier_list, hub, carrier)
    results, selected = None, None
    uid = current_user_id()

    if hub:
        if hub not in {h["iata_code"] for h in hub_list}:
            flash(f"{hub} is not a known transfer hub.", "error")
        else:
            results = fetch_all(Q_DELAY_BY_CARRIER, {"hub": hub})
            if carrier:
                selected = next((r for r in results if r["carrier_code"] == carrier), None)
                if selected and uid:
                    execute(
                        """INSERT INTO RecentLookups (user_id, airport_code, carrier_code, last_lookup_at)
                           VALUES (%s, %s, %s, NOW())
                           ON DUPLICATE KEY UPDATE last_lookup_at = NOW()""",
                        (uid, hub, carrier),
                    )
                elif carrier and not selected:
                    flash(
                        "No completed flights for that carrier into this hub "
                        "(or it is outside the top 15 by P80 delay).",
                        "info",
                    )
    elif q and not q_notes:
        flash("Enter a hub (dropdown or keyword) to look up delays.", "info")

    for note in q_notes:
        flash(note, "info" if "matched" in note or "from keyword" in note else "error")

    recent = []
    if uid:
        recent = fetch_all(
            """SELECT r.airport_code, r.carrier_code, c.carrier_name, r.last_lookup_at
               FROM RecentLookups r JOIN Carriers c ON c.carrier_code = r.carrier_code
               WHERE r.user_id = %s ORDER BY r.last_lookup_at DESC LIMIT 5""",
            (uid,),
        )
    return render_template(
        "lookup.html",
        hubs=hub_list,
        carriers=carrier_list,
        q=q,
        hub=hub,
        carrier=carrier,
        results=results,
        selected=selected,
        recent=recent,
        active="lookup",
    )


@app.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    airports, carriers_found = [], []
    if q:
        like = f"%{q}%"
        if MOCK_DB:
            airports, carriers_found = _mock.keyword_search(q)
        else:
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


def parse_trip_form(form):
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


@app.route("/trips")
@login_required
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
    assessments = call_assess_user_risk(uid)
    risk_rates = {}
    at_risk = {}
    for r in assessments:
        risk_rates[r["trip_id"]] = {
            "pct_connect": float(r["pct_connect"]),
            "safe_flights": int(r["safe_flights"]),
            "route_flights": int(r["route_flights"]),
            "allowed_delay_min": int(r["allowed_delay_min"]),
            "recommended_buffer_min": int(r.get("recommended_buffer_min") or 0),
            "risk_level": r.get("risk_level") or "ok",
            "hub_p80_delay": r.get("hub_p80_delay"),
        }
        if r.get("risk_level") == "risk":
            at_risk[r["trip_id"]] = r
    alerts = fetch_alerts(uid)
    return render_template(
        "trips.html",
        trips=rows,
        at_risk=at_risk,
        risk_rates=risk_rates,
        alerts=alerts,
        hubs=hubs(),
        carriers=carriers(),
        active="trips",
    )


@app.route("/trips/create", methods=["POST"])
@login_required
def trip_create():
    v, err = parse_trip_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("trips"))
    try:
        snap, err = save_trip_with_assessment(current_user_id(), v)
        if err:
            flash(err, "error")
        else:
            flash(
                f"Trip saved via transaction ({snap['risk_level']}, "
                f"{snap['pct_connect']}% connect, "
                f"recommended buffer {snap['recommended_buffer_min']}m).",
                "success",
            )
    except pymysql.err.MySQLError as e:
        flash(f"Could not save trip: {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.route("/trips/<int:trip_id>/update", methods=["POST"])
@login_required
def trip_update(trip_id):
    v, err = parse_trip_form(request.form)
    if err:
        flash(err, "error")
        return redirect(url_for("trips"))
    try:
        snap, err = save_trip_with_assessment(current_user_id(), v, trip_id=trip_id)
        if err:
            flash(err, "error")
        else:
            flash(
                f"Trip updated ({snap['risk_level']}, {snap['pct_connect']}% connect, "
                f"recommended buffer {snap['recommended_buffer_min']}m).",
                "success",
            )
    except pymysql.err.MySQLError as e:
        flash(f"Could not update trip: {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.route("/trips/<int:trip_id>/delete", methods=["POST"])
@login_required
def trip_delete(trip_id):
    n = execute(
        "DELETE FROM TrackedTrips WHERE trip_id=%s AND user_id=%s",
        (trip_id, current_user_id()),
    )
    flash("Trip deleted." if n else "Trip not found.", "success" if n else "error")
    return redirect(url_for("trips"))


@app.errorhandler(pymysql.err.OperationalError)
def db_unreachable(e):
    return render_template("error.html", message=str(e), active=""), 500


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", "5000")))
