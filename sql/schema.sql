USE connectsafe;

CREATE TABLE Users (
  user_id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) NOT NULL UNIQUE,
  email VARCHAR(255) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE Airports (
  iata_code CHAR(3) PRIMARY KEY,
  airport_name VARCHAR(150) NOT NULL,
  city VARCHAR(100) NOT NULL,
  mct_domestic INT NULL,
  is_hub BOOLEAN NOT NULL DEFAULT FALSE,
  CHECK (mct_domestic >= 0)
);

CREATE TABLE Carriers (
  carrier_code VARCHAR(10) PRIMARY KEY,
  carrier_name VARCHAR(100) NOT NULL
);

CREATE TABLE Flights (
  flight_id INT AUTO_INCREMENT PRIMARY KEY,
  fl_date DATE NOT NULL,
  carrier_code VARCHAR(10) NOT NULL,
  origin CHAR(3) NOT NULL,
  dest CHAR(3) NOT NULL,
  tail_num VARCHAR(10) NULL,
  crs_dep_time TIME NOT NULL,
  dep_time TIME NULL,
  taxi_out INT NULL,
  taxi_in INT NULL,
  crs_arr_time TIME NOT NULL,
  arr_time TIME NULL,
  arr_delay INT NULL,
  cancelled BOOLEAN NOT NULL,
  diverted BOOLEAN NOT NULL,
  carrier_delay INT NULL,
  weather_delay INT NULL,
  nas_delay INT NULL,
  late_aircraft_delay INT NULL,
  FOREIGN KEY (carrier_code) REFERENCES Carriers(carrier_code),
  FOREIGN KEY (origin) REFERENCES Airports(iata_code),
  FOREIGN KEY (dest) REFERENCES Airports(iata_code),
  CHECK (taxi_out >= 0),
  CHECK (taxi_in >= 0)
);

CREATE TABLE TrackedTrips (
  trip_id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL,
  origin_code CHAR(3) NOT NULL,
  hub_code CHAR(3) NOT NULL,
  carrier_code VARCHAR(10) NOT NULL,
  sched_arrival DATETIME NOT NULL,
  next_departure DATETIME NOT NULL,
  user_buffer_min INT NOT NULL DEFAULT 0,
  risk_percentile INT NOT NULL DEFAULT 80,
  notes VARCHAR(500) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
  FOREIGN KEY (origin_code) REFERENCES Airports(iata_code),
  FOREIGN KEY (hub_code) REFERENCES Airports(iata_code),
  FOREIGN KEY (carrier_code) REFERENCES Carriers(carrier_code),
  CHECK (risk_percentile IN (80, 90)),
  CHECK (user_buffer_min >= 0),
  CHECK (next_departure > sched_arrival),
  CHECK (origin_code <> hub_code)
);

CREATE TABLE RecentLookups (
  user_id INT NOT NULL,
  airport_code CHAR(3) NOT NULL,
  carrier_code VARCHAR(10) NOT NULL,
  last_lookup_at DATETIME NOT NULL,
  PRIMARY KEY (user_id, airport_code, carrier_code),
  FOREIGN KEY (user_id) REFERENCES Users(user_id) ON DELETE CASCADE,
  FOREIGN KEY (airport_code) REFERENCES Airports(iata_code),
  FOREIGN KEY (carrier_code) REFERENCES Carriers(carrier_code)
);

SHOW TABLES;

CREATE TABLE TripAlerts (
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

CREATE TABLE TripRiskSnapshots (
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
