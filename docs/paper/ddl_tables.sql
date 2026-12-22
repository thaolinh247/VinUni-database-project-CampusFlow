CREATE TABLE person_types (
  person_type_id  TINYINT UNSIGNED NOT NULL AUTO_INCREMENT,
  name            VARCHAR(30)      NOT NULL,
  PRIMARY KEY (person_type_id),
  UNIQUE KEY uq_person_types_name (name)
) ENGINE=InnoDB;

CREATE TABLE persons (
  person_id       INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  person_type_id  TINYINT UNSIGNED NOT NULL,
  full_name       VARCHAR(100)     NOT NULL,
  email           VARCHAR(255)     NOT NULL,
  phone_enc       VARBINARY(255)   NULL,
  status          ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (person_id),
  UNIQUE KEY uq_persons_email (email),
  CONSTRAINT fk_persons_type FOREIGN KEY (person_type_id)
    REFERENCES person_types (person_type_id)
) ENGINE=InnoDB;

CREATE TABLE app_users (
  user_id         INT UNSIGNED  NOT NULL AUTO_INCREMENT,
  person_id       INT UNSIGNED  NOT NULL,
  username        VARCHAR(50)   NOT NULL,
  password_hash   VARCHAR(255)  NOT NULL,
  role            ENUM('GUARD','OWNER','ADMIN','ANALYST') NOT NULL,
  is_active       BOOLEAN       NOT NULL DEFAULT TRUE,
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_app_users_username (username),
  UNIQUE KEY uq_app_users_person_role (person_id, role),
  CONSTRAINT fk_app_users_person FOREIGN KEY (person_id)
    REFERENCES persons (person_id)
) ENGINE=InnoDB;

CREATE TABLE vehicle_types (
  vehicle_type_id TINYINT UNSIGNED NOT NULL AUTO_INCREMENT,
  name            VARCHAR(30)      NOT NULL,
  PRIMARY KEY (vehicle_type_id),
  UNIQUE KEY uq_vehicle_types_name (name)
) ENGINE=InnoDB;

CREATE TABLE vehicles (
  vehicle_id      INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_type_id TINYINT UNSIGNED NOT NULL,
  owner_person_id INT UNSIGNED     NULL,
  plate_hmac      BINARY(32)       NOT NULL,
  plate_enc       VARBINARY(255)   NOT NULL,
  plate_masked    VARCHAR(20)      NOT NULL,
  status          ENUM('ACTIVE','RETIRED') NOT NULL DEFAULT 'ACTIVE',
  active_plate    BINARY(32) GENERATED ALWAYS AS
                    (IF(status = 'ACTIVE', plate_hmac, NULL)) STORED,
  PRIMARY KEY (vehicle_id),
  UNIQUE KEY uq_vehicles_active_plate (active_plate),
  KEY ix_vehicles_plate_hmac (plate_hmac),
  CONSTRAINT fk_vehicles_type FOREIGN KEY (vehicle_type_id)
    REFERENCES vehicle_types (vehicle_type_id),
  CONSTRAINT fk_vehicles_owner FOREIGN KEY (owner_person_id)
    REFERENCES persons (person_id)
) ENGINE=InnoDB;

CREATE TABLE permits (
  permit_id       INT UNSIGNED NOT NULL AUTO_INCREMENT,
  vehicle_id      INT UNSIGNED NOT NULL,
  valid_from      DATETIME     NOT NULL,
  valid_until     DATETIME     NULL,
  status          ENUM('ACTIVE','SUSPENDED','REVOKED') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (permit_id),
  UNIQUE KEY uq_permits_id_vehicle (permit_id, vehicle_id),
  CONSTRAINT fk_permits_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT ck_permits_window CHECK (valid_until IS NULL OR valid_until > valid_from)
) ENGINE=InnoDB;

CREATE TABLE cards (
  card_id         INT UNSIGNED NOT NULL AUTO_INCREMENT,
  person_id       INT UNSIGNED NOT NULL,
  card_uid_hmac   BINARY(32)   NOT NULL,
  status          ENUM('ACTIVE','SUSPENDED','REVOKED') NOT NULL DEFAULT 'ACTIVE',
  issued_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (card_id),
  UNIQUE KEY uq_cards_uid (card_uid_hmac),
  CONSTRAINT fk_cards_person FOREIGN KEY (person_id)
    REFERENCES persons (person_id)
) ENGINE=InnoDB;

CREATE TABLE access_codes (
  code_id             INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_id          INT UNSIGNED     NOT NULL,
  code_type           ENUM('ENTRY','EXIT') NOT NULL,
  code_hmac           BINARY(32)       NOT NULL,
  created_at          DATETIME(3)      NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  expires_at          DATETIME(3)      NOT NULL,
  failed_attempts     TINYINT UNSIGNED NOT NULL DEFAULT 0,
  used_at             DATETIME(3)      NULL,
  revoked_at          DATETIME(3)      NULL,
  valid_flag          TINYINT GENERATED ALWAYS AS
                        (IF(used_at IS NULL AND revoked_at IS NULL, 1, NULL)) STORED,
  PRIMARY KEY (code_id),
  UNIQUE KEY uq_access_codes_hmac (code_hmac),
  UNIQUE KEY uq_access_codes_one_valid (vehicle_id, valid_flag),
  UNIQUE KEY uq_access_codes_id_vehicle (code_id, vehicle_id),
  CONSTRAINT fk_access_codes_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT ck_access_codes_expiry   CHECK (expires_at > created_at),
  CONSTRAINT ck_access_codes_attempts CHECK (failed_attempts BETWEEN 0 AND 5),
  CONSTRAINT ck_access_codes_used_xor_revoked CHECK (used_at IS NULL OR revoked_at IS NULL)
) ENGINE=InnoDB;

CREATE TABLE gates (
  gate_id         SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  gate_name       VARCHAR(50)       NOT NULL,
  status          ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (gate_id),
  UNIQUE KEY uq_gates_name (gate_name)
) ENGINE=InnoDB;

CREATE TABLE gate_lanes (
  lane_id         SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  gate_id         SMALLINT UNSIGNED NOT NULL,
  lane_name       VARCHAR(50)       NOT NULL,
  direction       ENUM('IN','OUT')  NOT NULL,
  status          ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (lane_id),
  UNIQUE KEY uq_gate_lanes_name (gate_id, lane_name),
  CONSTRAINT fk_gate_lanes_gate FOREIGN KEY (gate_id)
    REFERENCES gates (gate_id)
) ENGINE=InnoDB;

CREATE TABLE access_policies (
  policy_id         SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  person_type_id    TINYINT UNSIGNED  NULL,
  vehicle_type_id   TINYINT UNSIGNED  NULL,
  gate_id           SMALLINT UNSIGNED NULL,
  time_from         TIME              NULL,
  time_to           TIME              NULL,
  action            ENUM('ALLOW','DENY') NOT NULL,
  priority          SMALLINT UNSIGNED NOT NULL,
  max_dwell_minutes INT UNSIGNED      NULL,
  status            ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (policy_id),
  CONSTRAINT fk_policies_person_type FOREIGN KEY (person_type_id)
    REFERENCES person_types (person_type_id),
  CONSTRAINT fk_policies_vehicle_type FOREIGN KEY (vehicle_type_id)
    REFERENCES vehicle_types (vehicle_type_id),
  CONSTRAINT fk_policies_gate FOREIGN KEY (gate_id)
    REFERENCES gates (gate_id),
  CONSTRAINT ck_policies_window_pair CHECK ((time_from IS NULL) = (time_to IS NULL)),
  CONSTRAINT ck_policies_window_nonempty CHECK (time_from <> time_to),
  CONSTRAINT ck_policies_dwell CHECK (max_dwell_minutes IS NULL
                                      OR (action = 'ALLOW' AND max_dwell_minutes > 0))
) ENGINE=InnoDB;

CREATE TABLE guest_passes (
  guest_pass_id     INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_id        INT UNSIGNED     NOT NULL,
  person_type_id    TINYINT UNSIGNED NOT NULL,
  issued_by         INT UNSIGNED     NOT NULL,
  visitor_name      VARCHAR(100)     NOT NULL,
  visitor_phone_enc VARBINARY(255)   NULL,
  issued_at         DATETIME(3)      NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  valid_until       DATETIME(3)      NOT NULL,
  status            ENUM('ACTIVE','REVOKED') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (guest_pass_id),
  UNIQUE KEY uq_guest_passes_id_vehicle (guest_pass_id, vehicle_id),
  CONSTRAINT fk_guest_passes_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT fk_guest_passes_person_type FOREIGN KEY (person_type_id)
    REFERENCES person_types (person_type_id),
  CONSTRAINT fk_guest_passes_issuer FOREIGN KEY (issued_by)
    REFERENCES app_users (user_id),
  CONSTRAINT ck_guest_passes_window CHECK (valid_until > issued_at)
) ENGINE=InnoDB;

CREATE TABLE blacklist (
  blacklist_id    INT UNSIGNED NOT NULL AUTO_INCREMENT,
  vehicle_id      INT UNSIGNED NOT NULL,
  reason          VARCHAR(255) NOT NULL,
  valid_from      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  valid_until     DATETIME     NULL,
  PRIMARY KEY (blacklist_id),
  CONSTRAINT fk_blacklist_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT ck_blacklist_window CHECK (valid_until IS NULL OR valid_until > valid_from)
) ENGINE=InnoDB;

CREATE TABLE parking_sessions (
  session_id      BIGINT UNSIGNED   NOT NULL AUTO_INCREMENT,
  vehicle_id      INT UNSIGNED      NOT NULL,
  permit_id       INT UNSIGNED      NULL,
  guest_pass_id   INT UNSIGNED      NULL,
  entry_card_id   INT UNSIGNED      NULL,
  entry_code_id   INT UNSIGNED      NULL,
  exit_code_id    INT UNSIGNED      NULL,
  entry_lane_id   SMALLINT UNSIGNED NOT NULL,
  exit_lane_id    SMALLINT UNSIGNED NULL,
  policy_id       SMALLINT UNSIGNED NULL,
  applied_person_type_id TINYINT UNSIGNED NOT NULL,
  applied_max_dwell_minutes INT UNSIGNED NULL,
  entry_time      DATETIME(3)       NOT NULL,
  exit_time       DATETIME(3)       NULL,
  open_flag       TINYINT GENERATED ALWAYS AS (IF(exit_time IS NULL, 1, NULL)) STORED,
  PRIMARY KEY (session_id),
  UNIQUE KEY uq_sessions_one_open (vehicle_id, open_flag),
  UNIQUE KEY uq_sessions_guest_pass (guest_pass_id),
  UNIQUE KEY uq_sessions_entry_code (entry_code_id),
  UNIQUE KEY uq_sessions_exit_code (exit_code_id),
  UNIQUE KEY uq_sessions_id_vehicle (session_id, vehicle_id),
  CONSTRAINT fk_sessions_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT fk_sessions_permit FOREIGN KEY (permit_id, vehicle_id)
    REFERENCES permits (permit_id, vehicle_id),
  CONSTRAINT fk_sessions_guest_pass FOREIGN KEY (guest_pass_id, vehicle_id)
    REFERENCES guest_passes (guest_pass_id, vehicle_id),
  CONSTRAINT fk_sessions_entry_code FOREIGN KEY (entry_code_id, vehicle_id)
    REFERENCES access_codes (code_id, vehicle_id),
  CONSTRAINT fk_sessions_exit_code FOREIGN KEY (exit_code_id, vehicle_id)
    REFERENCES access_codes (code_id, vehicle_id),
  CONSTRAINT fk_sessions_entry_card FOREIGN KEY (entry_card_id)
    REFERENCES cards (card_id),
  CONSTRAINT fk_sessions_entry_lane FOREIGN KEY (entry_lane_id)
    REFERENCES gate_lanes (lane_id),
  CONSTRAINT fk_sessions_exit_lane FOREIGN KEY (exit_lane_id)
    REFERENCES gate_lanes (lane_id),
  CONSTRAINT fk_sessions_policy FOREIGN KEY (policy_id)
    REFERENCES access_policies (policy_id),
  CONSTRAINT fk_sessions_person_type FOREIGN KEY (applied_person_type_id)
    REFERENCES person_types (person_type_id),
  CONSTRAINT ck_sessions_one_authorization CHECK ((permit_id IS NULL) <> (guest_pass_id IS NULL)),
  CONSTRAINT ck_sessions_times CHECK (exit_time IS NULL OR exit_time >= entry_time),
  CONSTRAINT ck_sessions_exit_pair CHECK ((exit_lane_id IS NULL) = (exit_time IS NULL)),
  CONSTRAINT ck_sessions_one_entry_credential CHECK (entry_card_id IS NULL OR entry_code_id IS NULL),
  CONSTRAINT ck_sessions_exit_code_closed CHECK (exit_code_id IS NULL OR exit_time IS NOT NULL),
  CONSTRAINT ck_sessions_distinct_codes CHECK (entry_code_id IS NULL OR exit_code_id IS NULL
                                               OR entry_code_id <> exit_code_id),
  CONSTRAINT ck_sessions_dwell CHECK (applied_max_dwell_minutes IS NULL
    OR (policy_id IS NOT NULL AND applied_max_dwell_minutes > 0)),
  CONSTRAINT ck_sessions_guest_no_credentials CHECK (
    guest_pass_id IS NULL
    OR (entry_card_id IS NULL AND entry_code_id IS NULL AND exit_code_id IS NULL))
) ENGINE=InnoDB;

CREATE TABLE gate_events (
  event_id        BIGINT UNSIGNED   NOT NULL AUTO_INCREMENT,
  request_id      VARCHAR(64)       NOT NULL,
  request_fingerprint BINARY(32)    NULL,
  lane_id         SMALLINT UNSIGNED NOT NULL,
  vehicle_id      INT UNSIGNED      NULL,
  session_id      BIGINT UNSIGNED   NULL,
  card_id         INT UNSIGNED      NULL,
  code_id         INT UNSIGNED      NULL,
  presented_code_id INT UNSIGNED    NULL,
  guest_pass_id   INT UNSIGNED      NULL,
  guard_user_id   INT UNSIGNED      NULL,
  direction       ENUM('IN','OUT')  NOT NULL,
  result          ENUM('ACCEPTED','REJECTED') NOT NULL,
  reject_reason   VARCHAR(40)       NULL,
  override_reason VARCHAR(255)      NULL,
  event_time      DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  accepted_session_id BIGINT UNSIGNED GENERATED ALWAYS AS
                    (IF(result = 'ACCEPTED', session_id, NULL)) STORED,
  PRIMARY KEY (event_id),
  UNIQUE KEY uq_gate_events_accepted_once (accepted_session_id, direction),
  UNIQUE KEY uq_gate_events_request (request_id),
  UNIQUE KEY uq_gate_events_id_session (event_id, session_id),
  CONSTRAINT fk_events_lane FOREIGN KEY (lane_id)
    REFERENCES gate_lanes (lane_id),
  CONSTRAINT fk_events_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT fk_events_session FOREIGN KEY (session_id, vehicle_id)
    REFERENCES parking_sessions (session_id, vehicle_id),
  CONSTRAINT fk_events_card FOREIGN KEY (card_id)
    REFERENCES cards (card_id),
  CONSTRAINT fk_events_code FOREIGN KEY (code_id, vehicle_id)
    REFERENCES access_codes (code_id, vehicle_id),
  CONSTRAINT fk_events_presented_code FOREIGN KEY (presented_code_id)
    REFERENCES access_codes (code_id),
  CONSTRAINT ck_events_code_presented CHECK (code_id IS NULL
    OR (presented_code_id IS NOT NULL AND code_id = presented_code_id)),
  CONSTRAINT fk_events_guest_pass FOREIGN KEY (guest_pass_id, vehicle_id)
    REFERENCES guest_passes (guest_pass_id, vehicle_id),
  CONSTRAINT ck_events_vehicle_known CHECK (vehicle_id IS NOT NULL
    OR (session_id IS NULL AND code_id IS NULL AND guest_pass_id IS NULL)),
  CONSTRAINT fk_events_guard FOREIGN KEY (guard_user_id)
    REFERENCES app_users (user_id),
  CONSTRAINT ck_events_override CHECK ((guard_user_id IS NULL) = (override_reason IS NULL)),
  CONSTRAINT ck_events_reject   CHECK ((result = 'REJECTED') = (reject_reason IS NOT NULL))
) ENGINE=InnoDB;

CREATE TABLE alerts (
  alert_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id        BIGINT UNSIGNED NULL,
  event_id          BIGINT UNSIGNED NULL,
  alert_type        ENUM('DUPLICATE_ENTRY','EXIT_WITHOUT_SESSION','OVERSTAY','EXPIRED_PASS',
                         'CODE_LOCKED','BLACKLIST_HIT','MANUAL_OVERRIDE') NOT NULL,
  created_at        DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  resolved_at       DATETIME(3)     NULL,
  resolved_by       INT UNSIGNED    NULL,
  dedupe_session_id BIGINT UNSIGNED GENERATED ALWAYS AS
                      (IF(alert_type IN ('MANUAL_OVERRIDE', 'CODE_LOCKED'), NULL, session_id)) STORED,
  PRIMARY KEY (alert_id),
  UNIQUE KEY uq_alerts_once_per_session (dedupe_session_id, alert_type),
  CONSTRAINT fk_alerts_session FOREIGN KEY (session_id)
    REFERENCES parking_sessions (session_id),
  CONSTRAINT fk_alerts_event FOREIGN KEY (event_id)
    REFERENCES gate_events (event_id),
  CONSTRAINT fk_alerts_event_session FOREIGN KEY (event_id, session_id)
    REFERENCES gate_events (event_id, session_id),
  CONSTRAINT fk_alerts_resolver FOREIGN KEY (resolved_by)
    REFERENCES app_users (user_id),
  CONSTRAINT ck_alerts_source   CHECK (session_id IS NOT NULL OR event_id IS NOT NULL),
  CONSTRAINT ck_alerts_resolved CHECK ((resolved_at IS NULL) = (resolved_by IS NULL)),
  CONSTRAINT ck_alerts_times    CHECK (resolved_at IS NULL OR resolved_at >= created_at)
) ENGINE=InnoDB;

CREATE TABLE audit_logs (
  audit_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  changed_by      INT UNSIGNED    NOT NULL,
  table_name      VARCHAR(64)     NOT NULL,
  record_id       BIGINT UNSIGNED NOT NULL,
  action          ENUM('INSERT','UPDATE','DELETE') NOT NULL,
  old_value       JSON            NULL,
  new_value       JSON            NULL,
  changed_at      DATETIME(3)     NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (audit_id),
  CONSTRAINT fk_audit_user FOREIGN KEY (changed_by)
    REFERENCES app_users (user_id),
  CONSTRAINT ck_audit_values CHECK (old_value IS NOT NULL OR new_value IS NOT NULL)
) ENGINE=InnoDB;
