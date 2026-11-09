import os
from contextlib import contextmanager

import pymysql
import pymysql.cursors
from flask import Flask, flash, redirect, render_template, request, url_for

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

# No login yet: all trips/lookups belong to this user (Users table, auto-generated).
CURRENT_USER_ID = int(os.environ.get("CURRENT_USER_ID", "1"))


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


def execute(sql, params=None):
    with db() as conn, conn.cursor() as cur:
        n = cur.execute(sql, params or ())
        conn.commit()
        return n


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

# Advanced Query 2 from advanced_queries.sql, with user_id = 1 replaced by %(uid)s.
Q_AT_RISK = """
SELECT x.trip_id, x.origin_code, x.hub_code, x.carrier_name, x.layover_min,
       x.allowed_delay_min, x.risk_percentile, x.safe_flights, x.route_flights,
       ROUND(100 * x.safe_flights / x.route_flights, 1) AS pct_connect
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
WHERE x.safe_flights < (x.risk_percentile / 100) * x.route_flights
ORDER BY pct_connect, x.trip_id
LIMIT 15
"""


def hubs():
    return fetch_all(
        "SELECT iata_code, airport_name FROM Airports WHERE is_hub = 1 ORDER BY iata_code"
    )


def carriers():
    return fetch_all("SELECT carrier_code, carrier_name FROM Carriers ORDER BY carrier_name")


# ---------------------------------------------------------------- lookup (Retrieve)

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

    if hub:
        if hub not in {h["iata_code"] for h in hub_list}:
            flash(f"{hub} is not a known transfer hub.", "error")
        else:
            results = fetch_all(Q_DELAY_BY_CARRIER, {"hub": hub})
            if carrier:
                selected = next((r for r in results if r["carrier_code"] == carrier), None)
                if selected:
                    # Record in RecentLookups (composite PK: user, airport, carrier)
                    execute(
                        """INSERT INTO RecentLookups (user_id, airport_code, carrier_code, last_lookup_at)
                           VALUES (%s, %s, %s, NOW())
                           ON DUPLICATE KEY UPDATE last_lookup_at = NOW()""",
                        (CURRENT_USER_ID, hub, carrier),
                    )
                else:
                    flash("No completed flights for that carrier into this hub "
                          "(or it is outside the top 15 by P80 delay).", "info")

    recent = fetch_all(
        """SELECT r.airport_code, r.carrier_code, c.carrier_name, r.last_lookup_at
           FROM RecentLookups r JOIN Carriers c ON c.carrier_code = r.carrier_code
           WHERE r.user_id = %s ORDER BY r.last_lookup_at DESC LIMIT 5""",
        (CURRENT_USER_ID,),
    )
    return render_template(
        "lookup.html", hubs=hub_list, carriers=carrier_list, hub=hub, carrier=carrier,
        results=results, selected=selected, recent=recent, active="lookup",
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


@app.route("/trips")
def trips():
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
        (CURRENT_USER_ID,),
    )
    at_risk = None
    if request.args.get("risk"):
        # Slow without the Stage 3 composite index on Flights; see README.
        at_risk = {r["trip_id"]: r for r in fetch_all(Q_AT_RISK, {"uid": CURRENT_USER_ID})}
    return render_template(
        "trips.html", trips=rows, at_risk=at_risk, hubs=hubs(), carriers=carriers(),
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
            (CURRENT_USER_ID, v["origin_code"], v["hub_code"], v["carrier_code"],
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
             trip_id, CURRENT_USER_ID),
        )
        flash("Trip updated." if n else "No changes made.", "success" if n else "info")
    except pymysql.err.MySQLError as e:
        flash(f"Could not update trip: {e.args[-1]}", "error")
    return redirect(url_for("trips"))


@app.route("/trips/<int:trip_id>/delete", methods=["POST"])
def trip_delete(trip_id):
    n = execute(
        "DELETE FROM TrackedTrips WHERE trip_id=%s AND user_id=%s", (trip_id, CURRENT_USER_ID)
    )
    flash("Trip deleted." if n else "Trip not found.", "success" if n else "error")
    return redirect(url_for("trips"))


@app.errorhandler(pymysql.err.OperationalError)
def db_unreachable(e):
    return render_template("error.html", message=str(e), active=""), 500


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", "5000")))
