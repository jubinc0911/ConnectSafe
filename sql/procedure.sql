USE connectsafe;

-- ---------------------------------------------------------------------------
-- TripAlerts: only needed if your trigger migration has not created it yet.
-- The procedure and app.py use exactly these 7 columns. If your existing
-- TripAlerts has more NOT NULL columns, add them to the INSERT in the procedure.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS TripAlerts (
  alert_id INT AUTO_INCREMENT PRIMARY KEY,
  trip_id INT NOT NULL,
  user_id INT NOT NULL,
  allowed_delay_min INT NOT NULL,
  message VARCHAR(255) NOT NULL,
  resolved BOOLEAN NOT NULL DEFAULT FALSE,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (trip_id) REFERENCES TrackedTrips(trip_id) ON DELETE CASCADE,
  FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
  INDEX idx_alerts_user_open (user_id, resolved, created_at)
);

-- ---------------------------------------------------------------------------
-- sp_assess_user_trips(user, sync_alerts)
--
-- Connection-risk report for every saved trip of one user.
--   * A cursor walks the user's trips (joined with the hub's MCT).
--   * For each trip one aggregate query over Flights counts the completed
--     route flights (same origin, hub as destination, same carrier) and the
--     "safe" ones (arr_delay <= allowed delay).
--   * IF/ELSEIF classifies the trip: ok / warning / risk / unknown, using exact
--     integer arithmetic (safe * 100 >= percentile * route), so a trip at
--     79.96% is not rounded up to 80%.
--       ok       safe% >= risk_percentile
--       warning  safe% >= risk_percentile - 30
--       risk     below that
--       unknown  no matching flights, or the hub has no MCT
--   * Result set 1: one row per trip (join with Carriers).
--     Result set 2: summary per risk level (GROUP BY).
--   * p_sync_alerts = 1 also updates TripAlerts inside one transaction:
--     resolves open alerts of trips that are no longer 'risk' and opens one
--     alert for each 'risk' trip that has none. Any error rolls back.
--   * p_sync_alerts = 0 only reads.
--
-- Speed: the per-trip aggregate is covered by the Stage 3 index
-- idx_q2_c (origin, dest, carrier_code, cancelled, diverted, arr_delay).
-- A non-root app user needs EXECUTE and CREATE TEMPORARY TABLES.
-- ---------------------------------------------------------------------------
DROP PROCEDURE IF EXISTS sp_assess_user_trips;

DELIMITER $$

CREATE PROCEDURE sp_assess_user_trips(IN p_user_id INT, IN p_sync_alerts TINYINT)
MODIFIES SQL DATA
BEGIN
    DECLARE v_done     TINYINT DEFAULT 0;
    DECLARE v_trip_id  INT;
    DECLARE v_origin   CHAR(3);
    DECLARE v_hub      CHAR(3);
    DECLARE v_carrier  VARCHAR(10);
    DECLARE v_pctl     INT;
    DECLARE v_layover  INT;
    DECLARE v_allowed  INT;
    DECLARE v_route    INT;
    DECLARE v_safe     INT;
    DECLARE v_pct      DECIMAL(5,1);
    DECLARE v_level    VARCHAR(10);

    DECLARE c_trips CURSOR FOR
        SELECT t.trip_id, t.origin_code, t.hub_code, t.carrier_code, t.risk_percentile,
               TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure),
               TIMESTAMPDIFF(MINUTE, t.sched_arrival, t.next_departure)
                   - a.mct_domestic - t.user_buffer_min
        FROM TrackedTrips t
            JOIN Airports a ON a.iata_code = t.hub_code
        WHERE t.user_id = p_user_id
        ORDER BY t.trip_id;

    DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = 1;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        DROP TEMPORARY TABLE IF EXISTS tmp_trip_risk;
        RESIGNAL;
    END;

    DROP TEMPORARY TABLE IF EXISTS tmp_trip_risk;
    CREATE TEMPORARY TABLE tmp_trip_risk (
        trip_id           INT PRIMARY KEY,
        origin_code       CHAR(3)     NOT NULL,
        hub_code          CHAR(3)     NOT NULL,
        carrier_code      VARCHAR(10) NOT NULL,
        layover_min       INT         NOT NULL,
        allowed_delay_min INT         NULL,
        risk_percentile   INT         NOT NULL,
        route_flights     INT         NOT NULL,
        safe_flights      INT         NOT NULL,
        pct_connect       DECIMAL(5,1) NOT NULL,
        risk_level        VARCHAR(10) NOT NULL
    );

    OPEN c_trips;
    trip_loop: LOOP
        FETCH c_trips INTO v_trip_id, v_origin, v_hub, v_carrier, v_pctl, v_layover, v_allowed;
        IF v_done = 1 THEN
            LEAVE trip_loop;
        END IF;

        -- if v_allowed is NULL (hub without MCT) the comparison is NULL, so safe = 0
        SELECT COUNT(*), COALESCE(SUM(f.arr_delay <= v_allowed), 0)
          INTO v_route, v_safe
          FROM Flights f
         WHERE f.origin = v_origin
           AND f.dest = v_hub
           AND f.carrier_code = v_carrier
           AND f.cancelled = 0 AND f.diverted = 0
           AND f.arr_delay IS NOT NULL;

        IF v_route = 0 OR v_allowed IS NULL THEN
            SET v_pct = 0, v_level = 'unknown';
        ELSE
            SET v_pct = ROUND(100 * v_safe / v_route, 1);
            IF v_safe * 100 >= v_pctl * v_route THEN
                SET v_level = 'ok';
            ELSEIF v_safe * 100 >= (v_pctl - 30) * v_route THEN
                SET v_level = 'warning';
            ELSE
                SET v_level = 'risk';
            END IF;
        END IF;

        INSERT INTO tmp_trip_risk
            (trip_id, origin_code, hub_code, carrier_code, layover_min, allowed_delay_min,
             risk_percentile, route_flights, safe_flights, pct_connect, risk_level)
        VALUES
            (v_trip_id, v_origin, v_hub, v_carrier, v_layover, v_allowed,
             v_pctl, v_route, v_safe, v_pct, v_level);
    END LOOP trip_loop;
    CLOSE c_trips;

    IF p_sync_alerts = 1 THEN
        START TRANSACTION;

        UPDATE TripAlerts al
            JOIN tmp_trip_risk r ON r.trip_id = al.trip_id
           SET al.resolved = 1
         WHERE al.user_id = p_user_id
           AND al.resolved = 0
           AND r.risk_level <> 'risk'
           -- Never auto-resolve while the layover is shorter than MCT + buffer (allowed < 0,
           -- the case the existing trigger alerts on) or the hub's MCT is unknown (NULL).
           AND r.allowed_delay_min >= 0;

        INSERT INTO TripAlerts (trip_id, user_id, allowed_delay_min, message)
        SELECT r.trip_id, p_user_id, r.allowed_delay_min,
               CONCAT(r.origin_code, ' to ', r.hub_code, ': only ', r.pct_connect,
                      '% of ', r.route_flights, ' past flights connect (need ',
                      r.risk_percentile, '%).')
          FROM tmp_trip_risk r
         WHERE r.risk_level = 'risk'
           AND NOT EXISTS (SELECT 1
                             FROM TripAlerts al
                            WHERE al.trip_id = r.trip_id AND al.resolved = 0);

        COMMIT;
    END IF;

    SELECT r.trip_id, r.origin_code, r.hub_code, c.carrier_name, r.layover_min,
           r.allowed_delay_min, r.risk_percentile, r.safe_flights, r.route_flights,
           r.pct_connect, r.risk_level
      FROM tmp_trip_risk r
          JOIN Carriers c ON c.carrier_code = r.carrier_code
     ORDER BY r.pct_connect, r.trip_id;

    SELECT r.risk_level,
           COUNT(*) AS trips,
           ROUND(AVG(r.pct_connect), 1) AS avg_pct_connect,
           MIN(r.allowed_delay_min) AS tightest_allowed_delay_min
      FROM tmp_trip_risk r
     GROUP BY r.risk_level
     ORDER BY FIELD(r.risk_level, 'risk', 'warning', 'ok', 'unknown');

    DROP TEMPORARY TABLE tmp_trip_risk;
END$$

DELIMITER ;