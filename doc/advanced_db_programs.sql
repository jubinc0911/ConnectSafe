-- Stage 4 migration: alerts, risk snapshots, trigger, stored procedure, indexes.
-- Apply against connectsafe (Cloud SQL). Safe to re-run after DROP IF EXISTS blocks.

USE connectsafe;

-- ---------------------------------------------------------------- new tables
CREATE TABLE IF NOT EXISTS TripAlerts (
  alert_id INT AUTO_INCREMENT PRIMARY KEY,
  trip_id INT NOT NULL,
  user_id INT NOT NULL,
  allowed_delay_min INT NOT NULL,
  message VARCHAR(255) NOT NULL,
  resolved TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (trip_id) REFERENCES TrackedTrips(trip_id) ON DELETE CASCADE,
  FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
  CHECK (resolved IN (0, 1))
);

CREATE TABLE IF NOT EXISTS TripRiskSnapshots (
  snapshot_id INT AUTO_INCREMENT PRIMARY KEY,
  trip_id INT NOT NULL,
  user_id INT NOT NULL,
  layover_min INT NOT NULL,
  allowed_delay_min INT NOT NULL,
  route_flights INT NOT NULL,
  safe_flights INT NOT NULL,
  pct_connect DECIMAL(5,1) NOT NULL,
  hub_p80_delay INT NULL,
  recommended_buffer_min INT NOT NULL,
  risk_level VARCHAR(10) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (trip_id) REFERENCES TrackedTrips(trip_id) ON DELETE CASCADE,
  FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
  CHECK (route_flights >= 0),
  CHECK (safe_flights >= 0),
  CHECK (pct_connect >= 0 AND pct_connect <= 100),
  CHECK (risk_level IN ('ok', 'warning', 'risk')),
  CHECK (recommended_buffer_min >= 0)
);

CREATE INDEX IF NOT EXISTS idx_tripalerts_user ON TripAlerts(user_id, resolved);
CREATE INDEX IF NOT EXISTS idx_risksnap_trip ON TripRiskSnapshots(trip_id, created_at);

-- Stage 3 / demo indexes for advanced queries
CREATE INDEX IF NOT EXISTS idx_flights_q1 ON Flights(dest, cancelled, diverted, carrier_code, arr_delay);
CREATE INDEX IF NOT EXISTS idx_flights_q2 ON Flights(origin, dest, carrier_code, cancelled, diverted, arr_delay);

-- ---------------------------------------------------------------- trigger
DROP TRIGGER IF EXISTS trg_trip_alert_after_insert;
DROP TRIGGER IF EXISTS trg_trip_alert_after_update;

DELIMITER //

CREATE TRIGGER trg_trip_alert_after_insert
AFTER INSERT ON TrackedTrips
FOR EACH ROW
BEGIN
  DECLARE v_mct INT DEFAULT 0;
  DECLARE v_layover INT;
  DECLARE v_allowed INT;

  SELECT COALESCE(mct_domestic, 0) INTO v_mct
  FROM Airports WHERE iata_code = NEW.hub_code;

  SET v_layover = TIMESTAMPDIFF(MINUTE, NEW.sched_arrival, NEW.next_departure);
  SET v_allowed = v_layover - v_mct - NEW.user_buffer_min;

  IF v_allowed < 0 THEN
    INSERT INTO TripAlerts (trip_id, user_id, allowed_delay_min, message, resolved)
    VALUES (
      NEW.trip_id,
      NEW.user_id,
      v_allowed,
      CONCAT('Layover too tight for ', NEW.origin_code, '→', NEW.hub_code,
             ' (allowed delay ', v_allowed, ' min).'),
      0
    );
  END IF;
END//

CREATE TRIGGER trg_trip_alert_after_update
AFTER UPDATE ON TrackedTrips
FOR EACH ROW
BEGIN
  DECLARE v_mct INT DEFAULT 0;
  DECLARE v_layover INT;
  DECLARE v_allowed INT;

  SELECT COALESCE(mct_domestic, 0) INTO v_mct
  FROM Airports WHERE iata_code = NEW.hub_code;

  SET v_layover = TIMESTAMPDIFF(MINUTE, NEW.sched_arrival, NEW.next_departure);
  SET v_allowed = v_layover - v_mct - NEW.user_buffer_min;

  IF v_allowed < 0 THEN
    INSERT INTO TripAlerts (trip_id, user_id, allowed_delay_min, message, resolved)
    VALUES (
      NEW.trip_id,
      NEW.user_id,
      v_allowed,
      CONCAT('Updated trip still tight for ', NEW.origin_code, '→', NEW.hub_code,
             ' (allowed delay ', v_allowed, ' min).'),
      0
    );
  ELSE
    UPDATE TripAlerts
    SET resolved = 1
    WHERE trip_id = NEW.trip_id AND resolved = 0;
  END IF;
END//

DELIMITER ;

-- ---------------------------------------------------------------- stored procedure
DROP PROCEDURE IF EXISTS sp_assess_user_risk;

DELIMITER //

CREATE PROCEDURE sp_assess_user_risk(IN p_user_id INT)
BEGIN
  -- Advanced query 1: connection success rate per trip (JOIN + correlated subqueries).
  -- Advanced query 2: hub/carrier P80-style delay via ordered distribution (aggregation + subquery).
  SELECT
    t.trip_id,
    t.origin_code,
    t.hub_code,
    c.carrier_name,
    t.risk_percentile,
    TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure) AS layover_min,
    TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
      - a.mct_domestic - t.user_buffer_min AS allowed_delay_min,
    q1.route_flights,
    q1.safe_flights,
    CASE
      WHEN q1.route_flights = 0 THEN 0
      ELSE ROUND(100 * q1.safe_flights / q1.route_flights, 1)
    END AS pct_connect,
    q2.hub_p80_delay,
    GREATEST(0, COALESCE(q2.hub_p80_delay, 0) + a.mct_domestic
                - TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
                + t.user_buffer_min) AS recommended_buffer_min,
    CASE
      WHEN q1.route_flights = 0 THEN 'warning'
      WHEN (100 * q1.safe_flights / q1.route_flights) < t.risk_percentile THEN 'risk'
      WHEN (100 * q1.safe_flights / q1.route_flights) < t.risk_percentile + 10 THEN 'warning'
      ELSE 'ok'
    END AS risk_level
  FROM TrackedTrips t
  JOIN Airports a ON a.iata_code = t.hub_code
  JOIN Carriers c ON c.carrier_code = t.carrier_code
  JOIN (
    SELECT
      t2.trip_id,
      (SELECT COUNT(*)
       FROM Flights f1
       WHERE f1.origin = t2.origin_code
         AND f1.dest = t2.hub_code
         AND f1.carrier_code = t2.carrier_code
         AND f1.cancelled = 0 AND f1.diverted = 0 AND f1.arr_delay IS NOT NULL
      ) AS route_flights,
      (SELECT COUNT(*)
       FROM Flights f2
       WHERE f2.origin = t2.origin_code
         AND f2.dest = t2.hub_code
         AND f2.carrier_code = t2.carrier_code
         AND f2.cancelled = 0 AND f2.diverted = 0 AND f2.arr_delay IS NOT NULL
         AND f2.arr_delay <= TIMESTAMPDIFF(MINUTE, t2.sched_arrival, t2.next_departure)
                             - (SELECT mct_domestic FROM Airports WHERE iata_code = t2.hub_code)
                             - t2.user_buffer_min
      ) AS safe_flights
    FROM TrackedTrips t2
    WHERE t2.user_id = p_user_id
  ) q1 ON q1.trip_id = t.trip_id
  LEFT JOIN (
    -- Advanced query 2: carrier avg arrival delay into hubs the user tracks
    -- (JOIN + GROUP BY aggregation; filtered via subquery on TrackedTrips).
    SELECT
      f.dest AS hub_code,
      f.carrier_code,
      CAST(ROUND(AVG(f.arr_delay)) AS SIGNED) AS hub_p80_delay
    FROM Flights f
    INNER JOIN (
      SELECT DISTINCT hub_code, carrier_code
      FROM TrackedTrips
      WHERE user_id = p_user_id
    ) u ON u.hub_code = f.dest AND u.carrier_code = f.carrier_code
    WHERE f.cancelled = 0
      AND f.diverted = 0
      AND f.arr_delay IS NOT NULL
    GROUP BY f.dest, f.carrier_code
  ) q2 ON q2.hub_code = t.hub_code AND q2.carrier_code = t.carrier_code
  WHERE t.user_id = p_user_id
  ORDER BY
    CASE
      WHEN q1.route_flights = 0 THEN 1
      WHEN (100 * q1.safe_flights / q1.route_flights) < t.risk_percentile THEN 0
      WHEN (100 * q1.safe_flights / q1.route_flights) < t.risk_percentile + 10 THEN 1
      ELSE 2
    END,
    pct_connect,
    t.trip_id;
END//

DELIMITER ;

-- ----------------------------------------------------------------
-- Transaction pattern used by the Flask app (save_trip_with_assessment)
-- Isolation: REPEATABLE READ — keeps historical Flights aggregates stable
-- while we insert the trip and its risk snapshot in one atomic unit.
-- ----------------------------------------------------------------
-- SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ;
-- START TRANSACTION;
--   INSERT INTO TrackedTrips (...) VALUES (...);   -- fires trg_trip_alert_after_insert
--   -- Advanced query A: route historical connect counts (subqueries on Flights)
--   -- Advanced query B: hub/carrier average delay (JOIN + GROUP BY)
--   INSERT INTO TripRiskSnapshots (...);
-- COMMIT;
-- -- On any error: ROLLBACK;
