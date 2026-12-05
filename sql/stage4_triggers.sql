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
