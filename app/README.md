# ConnectSafe (CS 411 Stage 4)

Flask + PyMySQL front end for the `connectsafe` MySQL database (GCP). Raw SQL only (no ORM).

## Run (mock UI, no Cloud SQL credits)

```bash
cd app
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MOCK_DB=1 PORT=5001 .venv/bin/python app.py
```

Mock demo login: `demo` / `demo123`.

## Run (real Cloud SQL)

```bash
# Terminal 1
cloud-sql-proxy illiniunion-connectsafe:us-east1:connect-safe --port 3307

# Terminal 2
cd app
source .env   # DB_HOST/PORT/USER/PASSWORD/NAME
# Apply Stage 4 SQL once:
#   MYSQL_PWD=... mysql --get-server-public-key -h 127.0.0.1 -P 3307 -u jubin connectsafe < ../sql/stage4_migration.sql
PORT=5001 .venv/bin/python app.py
```

Sign up a new user in the UI (seeded Users rows may not use werkzeug hashes).

## Pages

| Path | Feature |
|------|---------|
| `/signup`, `/login` | Auth against `Users` (or mock store) |
| `/lookup` | Advanced Query 1 — P80 delay by hub/carrier |
| `/search` | Keyword search on Airports + Carriers |
| `/trips` | CRUD via **transaction**; risk via **`CALL sp_assess_user_risk`**; alerts from **trigger** |

## Advanced DB programs

See `../doc/advanced_db_programs.sql` and `../sql/stage4_migration.sql`.

- Trigger: `trg_trip_alert_after_insert` / `_update` → `TripAlerts`
- Procedure: `sp_assess_user_risk(user_id)`
- Transaction: `save_trip_with_assessment` in `app.py` (`REPEATABLE READ`)

## Indexes (demo performance)

```sql
CREATE INDEX idx_flights_q1 ON Flights(dest, cancelled, diverted, carrier_code, arr_delay);
CREATE INDEX idx_flights_q2 ON Flights(origin, dest, carrier_code, cancelled, diverted, arr_delay);
```
