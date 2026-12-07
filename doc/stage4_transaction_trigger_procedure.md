# Stage 4: Transaction, Trigger, Stored Procedure

## 1. Transaction (Extend layover)
```python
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
```

## 2. Trigger (TripAlerts)

```sql
-- Stage 4: TripAlerts + triggers on TrackedTrips (tight layover -> alert).
-- SOURCE <filepath>/fa26-cs411-team042-IlliniJoin/sql/stage4_triggers.sql; to apply against connectsafe.

USE connectsafe;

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

DROP TRIGGER IF EXISTS trg_trip_alert_after_insert;
DROP TRIGGER IF EXISTS trg_trip_alert_after_update;

DELIMITER //

-- After insert: alert if layover_min - mct - buffer < 0
CREATE TRIGGER trg_trip_alert_after_insert
AFTER INSERT ON TrackedTrips
FOR EACH ROW
BEGIN
  DECLARE mct_domestic INT DEFAULT 0;
  DECLARE layover_min INT;
  DECLARE allowed_delay_min INT;

  SELECT a.mct_domestic INTO mct_domestic
  FROM Airports a
  WHERE a.iata_code = NEW.hub_code;

  SET layover_min = TIMESTAMPDIFF(MINUTE, NEW.sched_arrival, NEW.next_departure);
  SET allowed_delay_min = layover_min - IFNULL(mct_domestic, 0) - NEW.user_buffer_min;

  IF allowed_delay_min < 0 THEN
    INSERT INTO TripAlerts (trip_id, user_id, allowed_delay_min, message, resolved)
    VALUES (
      NEW.trip_id,
      NEW.user_id,
      allowed_delay_min,
      CONCAT('Layover too tight for ', NEW.origin_code, '->', NEW.hub_code,
             ' (allowed delay ', allowed_delay_min, ' min).'),
      0
    );
  END IF;
END//

-- After update: alert again if still tight, else mark alerts resolved
CREATE TRIGGER trg_trip_alert_after_update
AFTER UPDATE ON TrackedTrips
FOR EACH ROW
BEGIN
  DECLARE mct_domestic INT DEFAULT 0;
  DECLARE layover_min INT;
  DECLARE allowed_delay_min INT;

  SELECT a.mct_domestic INTO mct_domestic
  FROM Airports a
  WHERE a.iata_code = NEW.hub_code;

  SET layover_min = TIMESTAMPDIFF(MINUTE, NEW.sched_arrival, NEW.next_departure);
  SET allowed_delay_min = layover_min - IFNULL(mct_domestic, 0) - NEW.user_buffer_min;

  IF allowed_delay_min < 0 THEN
    INSERT INTO TripAlerts (trip_id, user_id, allowed_delay_min, message, resolved)
    VALUES (
      NEW.trip_id,
      NEW.user_id,
      allowed_delay_min,
      CONCAT('Updated trip still tight for ', NEW.origin_code, '->', NEW.hub_code,
             ' (allowed delay ', allowed_delay_min, ' min).'),
      0
    );
  ELSE
    UPDATE TripAlerts
    SET resolved = 1
    WHERE trip_id = NEW.trip_id AND resolved = 0;
  END IF;
END//

DELIMITER ;
```

## 3. Stored Procedure (sp_assess_user_trips)

```sql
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
```
