"""Explicit Phase A operations for the CampusFlow parking-policy migration."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Operation:
    key: str
    label: str
    sql: str
    kind: str
    target: str


AREAS = (
    ("CAR_GENERAL", "Designated car parking", "CAR"),
    ("MOTORCYCLE_GENERAL", "Designated motorbike parking", "MOTORCYCLE"),
    ("EV_ONLY", "Designated EV parking", "EV"),
    ("EV_CHARGING", "Designated EV charging", "EV_CHARGING"),
    ("DORMITORY", "Dormitory parking lot", "DORMITORY"),
)

OPERATIONS = (
    Operation("persons_columns", "persons ALTER group", """ALTER TABLE persons
  ADD COLUMN dormitory_resident BOOLEAN NOT NULL DEFAULT FALSE
    COMMENT 'Admin-verified resident student; dormitory parking exemption only'""", "alter", "persons"),
    Operation("vehicles_columns", "vehicles ALTER group", """ALTER TABLE vehicles
  ADD COLUMN is_electric BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN campus_service ENUM('NONE','TAXI','MOTORBIKE_TAXI','RIDE_HAILING') NOT NULL DEFAULT 'NONE',
  ADD COLUMN battery_type VARCHAR(80) NULL,
  ADD COLUMN required_charger_type VARCHAR(80) NULL,
  ADD CONSTRAINT ck_vehicle_battery_type CHECK (battery_type IS NULL OR is_electric = TRUE),
  ADD CONSTRAINT ck_vehicle_charger_type CHECK (required_charger_type IS NULL OR is_electric = TRUE)""", "alter", "vehicles"),
    Operation("parking_areas", "parking_areas table", """CREATE TABLE parking_areas (
  area_id SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  area_code VARCHAR(30) NOT NULL,
  area_name VARCHAR(100) NOT NULL,
  area_type ENUM('CAR','MOTORCYCLE','EV','EV_CHARGING','DORMITORY') NOT NULL,
  status ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (area_id), UNIQUE KEY uq_parking_areas_code (area_code),
  UNIQUE KEY uq_parking_areas_name (area_name)
) ENGINE=InnoDB""", "table", "parking_areas"),
    *(Operation(f"parking_area_{code.lower()}", f"parking area {code}", "", "seed", code) for code, _, _ in AREAS),
    Operation("parking_registrations", "parking_registrations table", """CREATE TABLE parking_registrations (
  registration_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  vehicle_id INT UNSIGNED NOT NULL, session_id BIGINT UNSIGNED NULL,
  expected_entry_at DATETIME(3) NOT NULL, expected_exit_at DATETIME(3) NOT NULL,
  notice_deadline_at DATETIME(3) NOT NULL,
  registered_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3), registered_by INT UNSIGNED NOT NULL,
  pending_vehicle_id INT UNSIGNED GENERATED ALWAYS AS (IF(session_id IS NULL, vehicle_id, NULL)) STORED,
  PRIMARY KEY (registration_id), UNIQUE KEY uq_parking_registrations_pending_vehicle (pending_vehicle_id),
  UNIQUE KEY uq_parking_registrations_session (session_id),
  KEY ix_parking_registrations_vehicle_time (vehicle_id, expected_entry_at),
  CONSTRAINT fk_parking_registrations_vehicle FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id),
  CONSTRAINT fk_parking_registrations_session_vehicle FOREIGN KEY (session_id, vehicle_id) REFERENCES parking_sessions(session_id, vehicle_id),
  CONSTRAINT fk_parking_registrations_guard FOREIGN KEY (registered_by) REFERENCES app_users(user_id),
  CONSTRAINT ck_parking_registration_window CHECK (expected_exit_at > expected_entry_at + INTERVAL 1 DAY),
  CONSTRAINT ck_parking_registration_deadline CHECK (notice_deadline_at < expected_entry_at + INTERVAL 1 DAY)
) ENGINE=InnoDB""", "table", "parking_registrations"),
    Operation("parking_area_assignments", "parking_area_assignments table", """CREATE TABLE parking_area_assignments (
  assignment_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id BIGINT UNSIGNED NOT NULL, vehicle_id INT UNSIGNED NOT NULL,
  area_id SMALLINT UNSIGNED NOT NULL, assigned_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  assigned_by INT UNSIGNED NOT NULL, PRIMARY KEY (assignment_id),
  KEY ix_parking_area_assignments_session_time (session_id, assigned_at, assignment_id),
  CONSTRAINT fk_parking_area_assignments_session_vehicle FOREIGN KEY (session_id, vehicle_id) REFERENCES parking_sessions(session_id, vehicle_id),
  CONSTRAINT fk_parking_area_assignments_area FOREIGN KEY (area_id) REFERENCES parking_areas(area_id),
  CONSTRAINT fk_parking_area_assignments_guard FOREIGN KEY (assigned_by) REFERENCES app_users(user_id)
) ENGINE=InnoDB""", "table", "parking_area_assignments"),
    Operation("parking_violations", "parking_violations table", """CREATE TABLE parking_violations (
  violation_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id BIGINT UNSIGNED NOT NULL, vehicle_id INT UNSIGNED NOT NULL,
  violation_type ENUM('IMPROPER_PARKING','UNREGISTERED_OVERSTAY') NOT NULL,
  period_no INT UNSIGNED NOT NULL DEFAULT 1, occurred_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  recorded_by INT UNSIGNED NOT NULL COMMENT 'Admin/Guard actor or established system actor user 0',
  fee_vnd INT UNSIGNED NOT NULL, fee_fund VARCHAR(80) NOT NULL DEFAULT 'Student Support Fund',
  details VARCHAR(255) NULL, notified_at DATETIME(3) NULL, notified_by INT UNSIGNED NULL,
  relocated_at DATETIME(3) NULL, relocation_cost_vnd INT UNSIGNED NULL,
  PRIMARY KEY (violation_id), UNIQUE KEY uq_parking_violation_period (session_id, violation_type, period_no),
  KEY ix_parking_violations_created (occurred_at, violation_id),
  CONSTRAINT fk_parking_violations_session_vehicle FOREIGN KEY (session_id, vehicle_id) REFERENCES parking_sessions(session_id, vehicle_id),
  CONSTRAINT fk_parking_violations_recorder FOREIGN KEY (recorded_by) REFERENCES app_users(user_id),
  CONSTRAINT fk_parking_violations_notifier FOREIGN KEY (notified_by) REFERENCES app_users(user_id),
  CONSTRAINT ck_parking_violation_fee CHECK (fee_vnd > 0),
  CONSTRAINT ck_parking_violation_fund CHECK (fee_fund = 'Student Support Fund'),
  CONSTRAINT ck_parking_violation_relocation CHECK ((relocated_at IS NULL AND relocation_cost_vnd IS NULL) OR (relocated_at IS NOT NULL AND relocation_cost_vnd IS NOT NULL)),
  CONSTRAINT ck_parking_violation_notice CHECK (relocated_at IS NULL OR notified_at IS NOT NULL)
) ENGINE=InnoDB""", "table", "parking_violations"),
)
