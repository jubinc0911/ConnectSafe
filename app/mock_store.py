"""In-memory stand-in for Cloud SQL. Enabled with MOCK_DB=1."""
from datetime import datetime

from werkzeug.security import check_password_hash, generate_password_hash

HUBS = [
    {"iata_code": "ATL", "airport_name": "Hartsfield-Jackson Atlanta International"},
    {"iata_code": "CLT", "airport_name": "Charlotte Douglas International"},
    {"iata_code": "DEN", "airport_name": "Denver International"},
    {"iata_code": "DFW", "airport_name": "Dallas/Fort Worth International"},
    {"iata_code": "ORD", "airport_name": "Chicago O'Hare International"},
]

CARRIERS = [
    {"carrier_code": "AA", "carrier_name": "American Airlines"},
    {"carrier_code": "DL", "carrier_name": "Delta Air Lines"},
    {"carrier_code": "F9", "carrier_name": "Frontier Airlines"},
    {"carrier_code": "UA", "carrier_name": "United Airlines"},
    {"carrier_code": "WN", "carrier_name": "Southwest Airlines"},
]

# Demo login: username demo / password demo123
_users = [
    {
        "user_id": 1,
        "username": "demo",
        "email": "demo@connectsafe.test",
        "password_hash": generate_password_hash("demo123"),
    }
]
_next_user_id = 2

_trips = [
    {
        "trip_id": 1,
        "user_id": 1,
        "origin_code": "LAX",
        "hub_code": "DEN",
        "carrier_code": "WN",
        "carrier_name": "Southwest Airlines",
        "mct_domestic": 40,
        "sched_arrival": datetime(2026, 11, 5, 21, 51),
        "next_departure": datetime(2026, 11, 12, 21, 51),
        "layover_min": 10080,
        "user_buffer_min": 10,
        "risk_percentile": 80,
        "notes": None,
    },
    {
        "trip_id": 2,
        "user_id": 1,
        "origin_code": "SAT",
        "hub_code": "DEN",
        "carrier_code": "WN",
        "carrier_name": "Southwest Airlines",
        "mct_domestic": 40,
        "sched_arrival": datetime(2026, 6, 14, 6, 45),
        "next_departure": datetime(2026, 6, 14, 8, 15),
        "layover_min": 90,
        "user_buffer_min": 60,
        "risk_percentile": 80,
        "notes": None,
    },
    {
        "trip_id": 3,
        "user_id": 1,
        "origin_code": "FLL",
        "hub_code": "DFW",
        "carrier_code": "F9",
        "carrier_name": "Frontier Airlines",
        "mct_domestic": 40,
        "sched_arrival": datetime(2026, 6, 5, 21, 24),
        "next_departure": datetime(2026, 6, 5, 22, 4),
        "layover_min": 40,
        "user_buffer_min": 60,
        "risk_percentile": 90,
        "notes": None,
    },
    {
        "trip_id": 4,
        "user_id": 1,
        "origin_code": "BUR",
        "hub_code": "DEN",
        "carrier_code": "WN",
        "carrier_name": "Southwest Airlines",
        "mct_domestic": 40,
        "sched_arrival": datetime(2026, 11, 10, 14, 0),
        "next_departure": datetime(2026, 11, 10, 15, 30),
        "layover_min": 90,
        "user_buffer_min": 15,
        "risk_percentile": 80,
        "notes": "Manual override saved",
    },
    {
        "trip_id": 5,
        "user_id": 1,
        "origin_code": "SEA",
        "hub_code": "ORD",
        "carrier_code": "UA",
        "carrier_name": "United Airlines",
        "mct_domestic": 45,
        "sched_arrival": datetime(2026, 12, 1, 9, 10),
        "next_departure": datetime(2026, 12, 1, 10, 40),
        "layover_min": 90,
        "user_buffer_min": 20,
        "risk_percentile": 80,
        "notes": None,
    },
]

_risk = {}
_alerts = []
_next_alert_id = 1

_recent = [
    {
        "user_id": 1,
        "airport_code": "CLT",
        "carrier_code": "AA",
        "carrier_name": "American Airlines",
        "last_lookup_at": datetime(2026, 11, 9, 3, 49),
    }
]

_next_id = 6


def _estimate_pct(allowed_delay_min):
    """Map allowed delay to a synthetic historical connect rate for UI demos."""
    if allowed_delay_min <= -40:
        return 35.0
    if allowed_delay_min <= 0:
        return round(55.0 + allowed_delay_min * 0.5, 1)  # 35..55
    if allowed_delay_min <= 40:
        return round(70.0 + allowed_delay_min * 0.4, 1)  # 70..86
    return round(min(98.0, 86.0 + (allowed_delay_min - 40) * 0.05), 1)


def _recompute_risk(trip):
    allowed = trip["layover_min"] - trip["mct_domestic"] - trip["user_buffer_min"]
    pct = _estimate_pct(allowed)
    route_flights = 1000
    safe = int(round(route_flights * pct / 100.0))
    _risk[trip["trip_id"]] = {
        "pct_connect": pct,
        "safe_flights": safe,
        "route_flights": route_flights,
        "allowed_delay_min": allowed,
    }
    return _risk[trip["trip_id"]]


def _sync_all_risk():
    for trip in _trips:
        _recompute_risk(trip)


_sync_all_risk()


def hubs():
    return list(HUBS)


def carriers():
    return list(CARRIERS)


def get_user(user_id):
    return next((u for u in _users if u["user_id"] == user_id), None)


def find_user_by_username(username):
    uname = (username or "").strip().lower()
    return next((u for u in _users if u["username"].lower() == uname), None)


def find_user_by_email(email):
    mail = (email or "").strip().lower()
    return next((u for u in _users if u["email"].lower() == mail), None)


def create_user(username, email, password):
    global _next_user_id
    username = (username or "").strip()
    email = (email or "").strip().lower()
    if not username or not email or not password:
        return None, "Username, email, and password are required."
    if len(username) < 3:
        return None, "Username must be at least 3 characters."
    if len(password) < 6:
        return None, "Password must be at least 6 characters."
    if find_user_by_username(username):
        return None, "That username is already taken."
    if find_user_by_email(email):
        return None, "That email is already registered."
    user = {
        "user_id": _next_user_id,
        "username": username,
        "email": email,
        "password_hash": generate_password_hash(password),
    }
    _users.append(user)
    _next_user_id += 1
    return user, None


def authenticate(username, password):
    user = find_user_by_username(username)
    if not user or not check_password_hash(user["password_hash"], password or ""):
        return None
    return user


def _uid_from_params(params):
    if isinstance(params, dict):
        return params.get("uid") or params.get("user_id")
    if params:
        return params[0]
    return None


def fetch_all(sql, params=None):
    params = params or ()
    s = " ".join(sql.split())

    if "FROM Airports WHERE is_hub" in s:
        return hubs()
    if "FROM Carriers" in s and "ORDER BY carrier_name" in s:
        return carriers()
    if "FROM TrackedTrips t" in s and "layover_min" in s and "pct_connect" not in s:
        uid = _uid_from_params(params)
        rows = [t for t in _trips if uid is None or t["user_id"] == uid]
        return sorted(rows, key=lambda t: (t["next_departure"], t["trip_id"]), reverse=True)
    if "pct_connect" in s and "safe_flights" in s:
        uid = _uid_from_params(params)
        rows = []
        for t in _trips:
            if uid is not None and t["user_id"] != uid:
                continue
            stats = _recompute_risk(t)
            if stats["safe_flights"] >= (t["risk_percentile"] / 100) * stats["route_flights"]:
                continue
            rows.append(
                {
                    "trip_id": t["trip_id"],
                    "origin_code": t["origin_code"],
                    "hub_code": t["hub_code"],
                    "carrier_name": t["carrier_name"],
                    "layover_min": t["layover_min"],
                    "allowed_delay_min": stats["allowed_delay_min"],
                    "risk_percentile": t["risk_percentile"],
                    "safe_flights": stats["safe_flights"],
                    "route_flights": stats["route_flights"],
                    "pct_connect": stats["pct_connect"],
                }
            )
        rows.sort(key=lambda r: (r["pct_connect"], r["trip_id"]))
        return rows[:15]
    if "FROM RecentLookups" in s:
        uid = _uid_from_params(params)
        rows = [r for r in _recent if uid is None or r["user_id"] == uid]
        return sorted(rows, key=lambda r: r["last_lookup_at"], reverse=True)[:5]
    if "p80_delay" in s or "min_layover_min" in s:
        hub = None
        if isinstance(params, dict):
            hub = params.get("hub")
        rows = [
            {
                "carrier_code": "AA",
                "carrier_name": "American Airlines",
                "mct_domestic": 40,
                "flights": 112130,
                "avg_delay": 5.8,
                "p80_delay": 10,
                "min_layover_min": 50,
            },
            {
                "carrier_code": "UA",
                "carrier_name": "United Airlines",
                "mct_domestic": 40,
                "flights": 2539,
                "avg_delay": 12.1,
                "p80_delay": 23,
                "min_layover_min": 63,
            },
            {
                "carrier_code": "NK",
                "carrier_name": "Spirit Airlines",
                "mct_domestic": 40,
                "flights": 2681,
                "avg_delay": 18.4,
                "p80_delay": 29,
                "min_layover_min": 69,
            },
        ]
        # Keep hub unused but available for future filters.
        _ = hub
        return rows
    return []


def execute(sql, params=None):
    global _next_id
    params = params or ()
    s = " ".join(sql.split())

    if s.startswith("INSERT INTO TrackedTrips"):
        (
            _uid,
            origin,
            hub,
            carrier,
            sched,
            nxt,
            buffer_min,
            risk_pct,
            notes,
        ) = params
        carrier_name = next(
            (c["carrier_name"] for c in CARRIERS if c["carrier_code"] == carrier), carrier
        )
        mct = 40
        sched_dt = datetime.strptime(sched, "%Y-%m-%d %H:%M")
        next_dt = datetime.strptime(nxt, "%Y-%m-%d %H:%M")
        trip = {
            "trip_id": _next_id,
            "user_id": _uid,
            "origin_code": origin,
            "hub_code": hub,
            "carrier_code": carrier,
            "carrier_name": carrier_name,
            "mct_domestic": mct,
            "sched_arrival": sched_dt,
            "next_departure": next_dt,
            "layover_min": int((next_dt - sched_dt).total_seconds() // 60),
            "user_buffer_min": buffer_min,
            "risk_percentile": risk_pct,
            "notes": notes,
        }
        _trips.insert(0, trip)
        _recompute_risk(trip)
        _next_id += 1
        return 1

    if s.startswith("UPDATE TrackedTrips"):
        (
            origin,
            hub,
            carrier,
            sched,
            nxt,
            buffer_min,
            risk_pct,
            notes,
            trip_id,
            uid,
        ) = params
        for t in _trips:
            if t["trip_id"] == trip_id and t["user_id"] == uid:
                carrier_name = next(
                    (c["carrier_name"] for c in CARRIERS if c["carrier_code"] == carrier),
                    carrier,
                )
                sched_dt = datetime.strptime(sched, "%Y-%m-%d %H:%M")
                next_dt = datetime.strptime(nxt, "%Y-%m-%d %H:%M")
                t.update(
                    {
                        "origin_code": origin,
                        "hub_code": hub,
                        "carrier_code": carrier,
                        "carrier_name": carrier_name,
                        "sched_arrival": sched_dt,
                        "next_departure": next_dt,
                        "layover_min": int((next_dt - sched_dt).total_seconds() // 60),
                        "user_buffer_min": buffer_min,
                        "risk_percentile": risk_pct,
                        "notes": notes,
                    }
                )
                _recompute_risk(t)
                return 1
        return 0

    if s.startswith("DELETE FROM TrackedTrips"):
        trip_id, uid = params
        before = len(_trips)
        _trips[:] = [t for t in _trips if not (t["trip_id"] == trip_id and t["user_id"] == uid)]
        if len(_trips) < before:
            _risk.pop(trip_id, None)
            return 1
        return 0

    if "INSERT INTO RecentLookups" in s:
        uid, hub, carrier = params
        carrier_name = next(
            (c["carrier_name"] for c in CARRIERS if c["carrier_code"] == carrier), carrier
        )
        for row in _recent:
            if (
                row["user_id"] == uid
                and row["airport_code"] == hub
                and row["carrier_code"] == carrier
            ):
                row["last_lookup_at"] = datetime.now()
                return 1
        _recent.insert(
            0,
            {
                "user_id": uid,
                "airport_code": hub,
                "carrier_code": carrier,
                "carrier_name": carrier_name,
                "last_lookup_at": datetime.now(),
            },
        )
        return 1

    return 0


def risk_rates(user_id=None):
    """Trip connect rates for donut charts (mock only)."""
    out = {}
    for trip in _trips:
        if user_id is not None and trip["user_id"] != user_id:
            continue
        out[trip["trip_id"]] = _recompute_risk(trip)
    return out


def _fire_alert(trip):
    global _next_alert_id
    stats = _recompute_risk(trip)
    allowed = stats["allowed_delay_min"]
    if allowed < 0:
        _alerts.insert(
            0,
            {
                "alert_id": _next_alert_id,
                "trip_id": trip["trip_id"],
                "user_id": trip["user_id"],
                "allowed_delay_min": allowed,
                "message": (
                    f"Layover too tight for {trip['origin_code']}→{trip['hub_code']} "
                    f"(allowed delay {allowed} min)."
                ),
                "resolved": 0,
                "created_at": datetime.now(),
                "origin_code": trip["origin_code"],
                "hub_code": trip["hub_code"],
            },
        )
        _next_alert_id += 1
    else:
        for a in _alerts:
            if a["trip_id"] == trip["trip_id"] and a["resolved"] == 0:
                a["resolved"] = 1


def assess_user_risk(user_id):
    rows = []
    for t in _trips:
        if t["user_id"] != user_id:
            continue
        stats = _recompute_risk(t)
        pct = stats["pct_connect"]
        if pct < t["risk_percentile"]:
            level = "risk"
        elif pct < t["risk_percentile"] + 10:
            level = "warning"
        else:
            level = "ok"
        recommended = max(0, 15 + t["mct_domestic"] - t["layover_min"] + t["user_buffer_min"])
        rows.append(
            {
                "trip_id": t["trip_id"],
                "origin_code": t["origin_code"],
                "hub_code": t["hub_code"],
                "carrier_name": t["carrier_name"],
                "risk_percentile": t["risk_percentile"],
                "layover_min": t["layover_min"],
                "allowed_delay_min": stats["allowed_delay_min"],
                "route_flights": stats["route_flights"],
                "safe_flights": stats["safe_flights"],
                "pct_connect": pct,
                "hub_p80_delay": 15,
                "recommended_buffer_min": recommended,
                "risk_level": level,
            }
        )
    rows.sort(
        key=lambda r: ({"risk": 0, "warning": 1, "ok": 2}[r["risk_level"]], r["pct_connect"], r["trip_id"])
    )
    return rows


def fetch_alerts(user_id):
    return [a for a in _alerts if a["user_id"] == user_id and a["resolved"] == 0][:20]


def save_trip_with_assessment(uid, v, trip_id=None):
    global _next_id
    carrier_name = next(
        (c["carrier_name"] for c in CARRIERS if c["carrier_code"] == v["carrier_code"]),
        v["carrier_code"],
    )
    mct = 40
    sched_dt = datetime.strptime(v["sched_arrival"], "%Y-%m-%d %H:%M")
    next_dt = datetime.strptime(v["next_departure"], "%Y-%m-%d %H:%M")
    layover = int((next_dt - sched_dt).total_seconds() // 60)

    if trip_id is None:
        trip = {
            "trip_id": _next_id,
            "user_id": uid,
            "origin_code": v["origin_code"],
            "hub_code": v["hub_code"],
            "carrier_code": v["carrier_code"],
            "carrier_name": carrier_name,
            "mct_domestic": mct,
            "sched_arrival": sched_dt,
            "next_departure": next_dt,
            "layover_min": layover,
            "user_buffer_min": v["user_buffer_min"],
            "risk_percentile": v["risk_percentile"],
            "notes": v["notes"],
        }
        _trips.insert(0, trip)
        _next_id += 1
    else:
        trip = next((t for t in _trips if t["trip_id"] == trip_id and t["user_id"] == uid), None)
        if not trip:
            return None, "Trip not found."
        trip.update(
            {
                "origin_code": v["origin_code"],
                "hub_code": v["hub_code"],
                "carrier_code": v["carrier_code"],
                "carrier_name": carrier_name,
                "sched_arrival": sched_dt,
                "next_departure": next_dt,
                "layover_min": layover,
                "user_buffer_min": v["user_buffer_min"],
                "risk_percentile": v["risk_percentile"],
                "notes": v["notes"],
            }
        )

    stats = _recompute_risk(trip)
    _fire_alert(trip)
    pct = stats["pct_connect"]
    if pct < v["risk_percentile"]:
        level = "risk"
    elif pct < v["risk_percentile"] + 10:
        level = "warning"
    else:
        level = "ok"
    recommended = max(0, 15 + mct - layover + v["user_buffer_min"])
    return {
        "trip_id": trip["trip_id"],
        "pct_connect": pct,
        "risk_level": level,
        "recommended_buffer_min": recommended,
        "allowed_delay_min": stats["allowed_delay_min"],
    }, None


def keyword_search(q):
    q_lower = q.lower()
    airports = [
        h
        for h in HUBS
        if q_lower in h["iata_code"].lower() or q_lower in h["airport_name"].lower()
    ]
    # Expand with a few non-hub codes for demo search richness.
    extra = [
        {"iata_code": "LAX", "airport_name": "Los Angeles International", "city": "Los Angeles", "is_hub": 0, "mct_domestic": 45},
        {"iata_code": "SEA", "airport_name": "Seattle-Tacoma International", "city": "Seattle", "is_hub": 1, "mct_domestic": 40},
        {"iata_code": "HNL", "airport_name": "Daniel K. Inouye International", "city": "Honolulu", "is_hub": 0, "mct_domestic": 40},
    ]
    for a in extra:
        if q_lower in a["iata_code"].lower() or q_lower in a["airport_name"].lower() or q_lower in a["city"].lower():
            if not any(x["iata_code"] == a["iata_code"] for x in airports):
                airports.append(a)
    for h in airports:
        h.setdefault("city", h.get("airport_name", "").split()[0])
        h.setdefault("is_hub", 1 if h["iata_code"] in {x["iata_code"] for x in HUBS} else 0)
        h.setdefault("mct_domestic", 40)
    carriers = [
        c
        for c in CARRIERS
        if q_lower in c["carrier_code"].lower() or q_lower in c["carrier_name"].lower()
    ]
    return airports[:25], carriers[:25]


# Seed alerts for demo user's tight trips.
for _t in list(_trips):
    _fire_alert(_t)
