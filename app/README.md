# ConnectSafe (CS 411 Stage 4)

Flask + PyMySQL front end for the `connectsafe` MySQL database (GCP).

## Run
```
pip install -r requirements.txt
export DB_HOST=127.0.0.1      # Cloud SQL Auth Proxy, or the instance public IP
export DB_PORT=3306
export DB_USER=<user>
export DB_PASSWORD=<password>
export DB_NAME=connectsafe
python app.py                 # http://localhost:5000
```
Optional: `CURRENT_USER_ID` (default 1).

## Pages
- `/lookup`  Retrieval: Advanced Query 1 (P80 delay per carrier into a hub), plus RecentLookups insert/read.
- `/trips`   CRUD on TrackedTrips (create, read, update, delete). "Check missed-connection risk" runs Advanced Query 2.

## Notes
- Query 2 takes ~43 s without the Stage 3 index. Create it first:
  `CREATE INDEX idx_flights_q2 ON Flights(origin, dest, carrier_code, cancelled, diverted, arr_delay);`
  Query 1: `CREATE INDEX idx_flights_q1 ON Flights(dest, cancelled, diverted, carrier_code, arr_delay);`
- All SQL uses parameterized queries. There is no login yet; everything is scoped to `CURRENT_USER_ID`.
