USE connectsafe;

-- Query 1: P80 arrival delay per carrier at a hub (change 'ORD' in all four places)
SELECT c.carrier_name,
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
              WHERE dest = 'ORD' AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
              GROUP BY carrier_code, arr_delay) d1
            JOIN (SELECT carrier_code, arr_delay, COUNT(*) AS cnt
                  FROM Flights
                  WHERE dest = 'ORD' AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
                  GROUP BY carrier_code, arr_delay) d2
                ON d2.carrier_code = d1.carrier_code
               AND d2.arr_delay <= d1.arr_delay
            JOIN (SELECT carrier_code, COUNT(*) AS flights, AVG(arr_delay) AS avg_delay
                  FROM Flights
                  WHERE dest = 'ORD' AND cancelled = 0 AND diverted = 0 AND arr_delay IS NOT NULL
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
        ON a.iata_code = 'ORD'
ORDER BY p.p80_delay DESC, c.carrier_name
LIMIT 15;

-- Query 2: Saved trips at risk of a missed connection for one user (change user_id = 1)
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
    WHERE t.user_id = 1
) x
WHERE x.safe_flights < (x.risk_percentile / 100) * x.route_flights
ORDER BY pct_connect, x.trip_id
LIMIT 15;

-- Query 3: Delayed origin airports feeding a hub that users track (change 'ORD' in all three places)
SELECT o.iata_code AS origin,
       o.airport_name,
       COUNT(*) AS flights,
       ROUND(AVG(f.arr_delay), 1) AS avg_delay
FROM Flights f
    JOIN Airports o
        ON o.iata_code = f.origin
WHERE f.dest = 'ORD'
    AND f.cancelled = 0
    AND f.diverted = 0
    AND f.arr_delay IS NOT NULL
    AND EXISTS (SELECT *
                FROM TrackedTrips t
                WHERE t.origin_code = f.origin
                    AND t.hub_code = f.dest)
GROUP BY o.iata_code, o.airport_name
HAVING AVG(f.arr_delay) > (SELECT AVG(f2.arr_delay)
                           FROM Flights f2
                           WHERE f2.dest = 'ORD'
                               AND f2.cancelled = 0
                               AND f2.diverted = 0
                               AND f2.arr_delay IS NOT NULL)
    AND COUNT(*) > (SELECT AVG(cnt)
                    FROM (SELECT COUNT(*) AS cnt
                          FROM Flights f3
                          WHERE f3.dest = 'ORD'
                              AND f3.cancelled = 0
                              AND f3.diverted = 0
                              AND f3.arr_delay IS NOT NULL
                          GROUP BY f3.origin) PerOrigin)
ORDER BY avg_delay DESC, o.iata_code
LIMIT 15;
