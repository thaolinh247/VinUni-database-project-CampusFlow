-- =====================================================================
-- VinUni CampusFlow Database — schema (ERD v3, Dec 19 2026)
-- Target: MySQL 8.4 LTS (>= 8.0.18), InnoDB, utf8mb4
-- Source of truth for the design: project doc claude/ERD_schema.md
--
-- Conventions
--   * Raw plates, card UIDs, access codes and phone numbers are NEVER stored.
--     *_hmac  = keyed HMAC-SHA256 (32 bytes) computed in the app layer, used for lookup
--     *_enc   = ciphertext produced in the app layer
--   * All times are stored as local campus time (Asia/Ho_Chi_Minh, UTC+07:00).
--   * Statuses hold only states that cannot be derived (no EXPIRED / USED).
--   * Performance indexes beyond PK / UNIQUE / FK go in indexes.sql
--     (chosen from the workload with EXPLAIN ANALYZE).
--   * Append-only triggers, scheduled events, roles/grants and procedures
--     live in their own scripts.
-- =====================================================================

DROP DATABASE IF EXISTS campusflow;
CREATE DATABASE campusflow
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_ai_ci;
USE campusflow;

-- ---------------------------------------------------------------------
-- 1. People and accounts
-- ---------------------------------------------------------------------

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

-- One person may hold several accounts, at most one per role
-- (a guard who owns a car has a GUARD account and an OWNER account).
CREATE TABLE app_users (
  user_id         INT UNSIGNED  NOT NULL AUTO_INCREMENT,
  person_id       INT UNSIGNED  NOT NULL,
  username        VARCHAR(50)   NOT NULL,
  password_hash   VARCHAR(255)  NOT NULL,          -- bcrypt, computed in the app
  role            ENUM('GUARD','OWNER','ADMIN','ANALYST') NOT NULL,
  is_active       BOOLEAN       NOT NULL DEFAULT TRUE,
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_app_users_username (username),
  UNIQUE KEY uq_app_users_person_role (person_id, role),
  CONSTRAINT fk_app_users_person FOREIGN KEY (person_id)
    REFERENCES persons (person_id)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 2. Vehicles and credentials
-- ---------------------------------------------------------------------

CREATE TABLE vehicle_types (
  vehicle_type_id TINYINT UNSIGNED NOT NULL AUTO_INCREMENT,
  name            VARCHAR(30)      NOT NULL,
  PRIMARY KEY (vehicle_type_id),
  UNIQUE KEY uq_vehicle_types_name (name)
) ENGINE=InnoDB;

-- A vehicle row never changes owner. A sale retires the old row (status RETIRED)
-- and creates a new row for the new owner; history stays on the old row.
-- Only an ownerless row (guest vehicle) may later be given an owner.
-- Enforced by trigger trg_vehicles_owner_fixed (end of this file). Because of this
-- rule, a permit's holder and a code's issuer are always vehicles.owner_person_id,
-- so permits / access_codes store no person column (3NF: no transitive dependency).
CREATE TABLE vehicles (
  vehicle_id      INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_type_id TINYINT UNSIGNED NOT NULL,
  owner_person_id INT UNSIGNED     NULL,             -- NULL = unregistered / guest vehicle
  plate_hmac      BINARY(32)       NOT NULL,
  plate_enc       VARBINARY(255)   NOT NULL,
  plate_masked    VARCHAR(20)      NOT NULL,
  status          ENUM('ACTIVE','RETIRED') NOT NULL DEFAULT 'ACTIVE',
  -- at most one ACTIVE row per plate; RETIRED rows give NULL (not unique-checked)
  active_plate    BINARY(32) GENERATED ALWAYS AS
                    (IF(status = 'ACTIVE', plate_hmac, NULL)) STORED,
  PRIMARY KEY (vehicle_id),
  UNIQUE KEY uq_vehicles_active_plate (active_plate),
  KEY ix_vehicles_plate_hmac (plate_hmac),           -- history lookup across retired rows
  CONSTRAINT fk_vehicles_type FOREIGN KEY (vehicle_type_id)
    REFERENCES vehicle_types (vehicle_type_id),
  CONSTRAINT fk_vehicles_owner FOREIGN KEY (owner_person_id)
    REFERENCES persons (person_id)
) ENGINE=InnoDB;

-- The holder of a permit is the vehicle's owner (vehicles.owner_person_id).
-- Permits exist only for vehicles that have an owner (trigger trg_permits_owned).
-- Validity is the half-open interval [valid_from, valid_until); NULL valid_until = open-ended.
-- Non-revoked permits (ACTIVE or SUSPENDED) of one vehicle never overlap (triggers
-- trg_permits_no_overlap_*), so at any moment at most one permit can match an entry.
-- Renewal = a new permit starting at the old one's valid_until.
CREATE TABLE permits (
  permit_id       INT UNSIGNED NOT NULL AUTO_INCREMENT,
  vehicle_id      INT UNSIGNED NOT NULL,
  valid_from      DATETIME     NOT NULL,
  valid_until     DATETIME     NULL,                  -- NULL = open-ended
  status          ENUM('ACTIVE','SUSPENDED','REVOKED') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (permit_id),
  UNIQUE KEY uq_permits_id_vehicle (permit_id, vehicle_id),  -- target of session composite FK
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

-- Short-lived QR code letting someone else drive the vehicle.
-- Belongs to a vehicle; issued by its owner (vehicles.owner_person_id), so no issuer
-- column; codes exist only for vehicles that have an owner (trigger trg_access_codes_owned).
-- Times are DATETIME(3), like parking_sessions, so created_at >= entry_time compares exactly.
-- valid_flag = 1 while unused and unrevoked, NULL otherwise;
-- UNIQUE (vehicle_id, valid_flag) => at most one valid code per vehicle.
-- Expiry (expires_at) is checked in procedures; a scheduled event revokes expired codes.
CREATE TABLE access_codes (
  code_id             INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_id          INT UNSIGNED     NOT NULL,
  code_type           ENUM('ENTRY','EXIT') NOT NULL,
  code_hmac           BINARY(32)       NOT NULL,
  created_at          DATETIME(3)      NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  expires_at          DATETIME(3)      NOT NULL,      -- created_at + 1 hour, set by the procedure
  failed_attempts     TINYINT UNSIGNED NOT NULL DEFAULT 0,
  used_at             DATETIME(3)      NULL,
  revoked_at          DATETIME(3)      NULL,
  valid_flag          TINYINT GENERATED ALWAYS AS
                        (IF(used_at IS NULL AND revoked_at IS NULL, 1, NULL)) STORED,
  PRIMARY KEY (code_id),
  UNIQUE KEY uq_access_codes_hmac (code_hmac),
  UNIQUE KEY uq_access_codes_one_valid (vehicle_id, valid_flag),
  UNIQUE KEY uq_access_codes_id_vehicle (code_id, vehicle_id),  -- target of session composite FKs
  CONSTRAINT fk_access_codes_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT ck_access_codes_expiry   CHECK (expires_at > created_at),
  CONSTRAINT ck_access_codes_attempts CHECK (failed_attempts BETWEEN 0 AND 5),
  CONSTRAINT ck_access_codes_used_xor_revoked CHECK (used_at IS NULL OR revoked_at IS NULL)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 3. Gates and policies
-- ---------------------------------------------------------------------

CREATE TABLE gates (
  gate_id         SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  gate_name       VARCHAR(50)       NOT NULL,
  status          ENUM('ACTIVE','INACTIVE') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (gate_id),
  UNIQUE KEY uq_gates_name (gate_name)
) ENGINE=InnoDB;

-- One camera per lane. Procedures take lane_id; the gate is derived by join.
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

-- Checked on entry only. NULL in person_type_id / vehicle_type_id / gate_id = any.
-- time_from / time_to both NULL = all day; time_from > time_to = window crosses midnight.
-- Only ACTIVE policies are evaluated. Winner: highest priority, then DENY over ALLOW,
-- then the most specific (most non-NULL of person/vehicle type and gate), then lowest policy_id.
-- No match -> ALLOW with no dwell limit.
-- A policy already used by a session cannot have its rule changed (trigger
-- trg_policies_frozen): deactivate it and create a new one instead.
CREATE TABLE access_policies (
  policy_id         SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  person_type_id    TINYINT UNSIGNED  NULL,
  vehicle_type_id   TINYINT UNSIGNED  NULL,
  gate_id           SMALLINT UNSIGNED NULL,
  time_from         TIME              NULL,
  time_to           TIME              NULL,
  action            ENUM('ALLOW','DENY') NOT NULL,
  priority          SMALLINT UNSIGNED NOT NULL,
  max_dwell_minutes INT UNSIGNED      NULL,          -- NULL = no limit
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

-- ---------------------------------------------------------------------
-- 4. Guests and restrictions
-- ---------------------------------------------------------------------

-- Issued by a guard; single-use (one entry + its exit), enforced by
-- UNIQUE (guest_pass_id) on parking_sessions. Visitor details live here, not in persons.
-- Only for vehicles WITHOUT an owner (checked by the issuing procedure at issue time;
-- a guest vehicle may later get an owner, its old passes stay valid history).
-- Registered vehicles use the owner's card, an access code or a guard override.
CREATE TABLE guest_passes (
  guest_pass_id     INT UNSIGNED     NOT NULL AUTO_INCREMENT,
  vehicle_id        INT UNSIGNED     NOT NULL,
  person_type_id    TINYINT UNSIGNED NOT NULL,         -- VISITOR or DELIVERY (checked in procedure)
  issued_by         INT UNSIGNED     NOT NULL,         -- GUARD account (checked in procedure)
  visitor_name      VARCHAR(100)     NOT NULL,
  visitor_phone_enc VARBINARY(255)   NULL,
  issued_at         DATETIME(3)      NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  valid_until       DATETIME(3)      NOT NULL,
  status            ENUM('ACTIVE','REVOKED') NOT NULL DEFAULT 'ACTIVE',
  PRIMARY KEY (guest_pass_id),
  UNIQUE KEY uq_guest_passes_id_vehicle (guest_pass_id, vehicle_id),  -- target of session composite FK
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
  valid_until     DATETIME     NULL,                  -- NULL = permanent
  PRIMARY KEY (blacklist_id),
  CONSTRAINT fk_blacklist_vehicle FOREIGN KEY (vehicle_id)
    REFERENCES vehicles (vehicle_id),
  CONSTRAINT ck_blacklist_window CHECK (valid_until IS NULL OR valid_until > valid_from)
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 5. Gate activity
-- ---------------------------------------------------------------------

-- One visit of a vehicle. open_flag = 1 while open, NULL when closed;
-- UNIQUE (vehicle_id, open_flag) => at most one open session per vehicle.
-- Authorized by exactly one permit OR one guest pass. Composite FKs make the
-- permit / guest pass / codes belong to this session's vehicle
-- (MySQL skips a composite FK check when any of its columns is NULL).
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
  policy_id       SMALLINT UNSIGNED NULL,           -- ALLOW policy applied at entry (for reports)
  -- snapshot of the person type at entry: the owner's type for a permit session, the pass's
  -- type for a guest session. Reports group by it, so a later type change (student -> staff)
  -- does not rewrite past statistics.
  applied_person_type_id TINYINT UNSIGNED NOT NULL,
  -- snapshot of the policy's max_dwell_minutes at entry: later policy edits must not
  -- change how an old session is judged for OVERSTAY. NULL = no limit.
  applied_max_dwell_minutes INT UNSIGNED NULL,
  entry_time      DATETIME(3)       NOT NULL,
  exit_time       DATETIME(3)       NULL,
  open_flag       TINYINT GENERATED ALWAYS AS (IF(exit_time IS NULL, 1, NULL)) STORED,
  PRIMARY KEY (session_id),
  UNIQUE KEY uq_sessions_one_open (vehicle_id, open_flag),
  UNIQUE KEY uq_sessions_guest_pass (guest_pass_id),   -- guest pass is single-use
  UNIQUE KEY uq_sessions_entry_code (entry_code_id),   -- each code used once
  UNIQUE KEY uq_sessions_exit_code (exit_code_id),
  UNIQUE KEY uq_sessions_id_vehicle (session_id, vehicle_id),  -- target of gate_events composite FK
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

-- Every gate request, accepted or rejected. Append-only (triggers in triggers.sql).
-- direction = the operation requested (entry / exit procedure called), not the lane's
-- direction, so a mismatch can be logged as WRONG_DIRECTION.
-- guard_user_id NULL = automatic; set = guard override, which needs a reason.
-- Composite FKs: the session, code and guest pass of an event belong to its vehicle.
-- presented_code_id = the code actually scanned (any vehicle; NULL if the token matches
-- no code). code_id = the same code, filled only when it belongs to the event's vehicle.
-- So a code shown for another vehicle (plate mismatch) is logged with the plate's
-- vehicle_id, presented_code_id set, code_id NULL, reject_reason CODE_MISMATCH.
-- Cards belong to people, so the card-owner check stays in the procedures.
CREATE TABLE gate_events (
  event_id        BIGINT UNSIGNED   NOT NULL AUTO_INCREMENT,
  request_id      VARCHAR(64)       NOT NULL,          -- idempotency key from the gate
  lane_id         SMALLINT UNSIGNED NOT NULL,
  vehicle_id      INT UNSIGNED      NULL,
  session_id      BIGINT UNSIGNED   NULL,
  card_id         INT UNSIGNED      NULL,
  code_id         INT UNSIGNED      NULL,
  presented_code_id INT UNSIGNED    NULL,
  guest_pass_id   INT UNSIGNED      NULL,
  guard_user_id   INT UNSIGNED      NULL,              -- the guard who made an OVERRIDE, not the lane operator
  direction       ENUM('IN','OUT')  NOT NULL,
  result          ENUM('ACCEPTED','REJECTED') NOT NULL,
  reject_reason   VARCHAR(40)       NULL,              -- one of the codes listed in ERD_schema.md (e.g. BLACKLISTED, UNKNOWN_CARD)
  override_reason VARCHAR(255)      NULL,
  event_time      DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  -- session_id of ACCEPTED events only: with UNIQUE (accepted_session_id, direction)
  -- a session has at most one accepted IN and one accepted OUT; rejected events repeat freely
  accepted_session_id BIGINT UNSIGNED GENERATED ALWAYS AS
                    (IF(result = 'ACCEPTED', session_id, NULL)) STORED,
  PRIMARY KEY (event_id),
  UNIQUE KEY uq_gate_events_accepted_once (accepted_session_id, direction),
  UNIQUE KEY uq_gate_events_request (request_id),
  UNIQUE KEY uq_gate_events_id_session (event_id, session_id),  -- target of alerts composite FK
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
    OR (presented_code_id IS NOT NULL AND code_id = presented_code_id)),  -- NULL compare is UNKNOWN, which CHECK lets through
  CONSTRAINT fk_events_guest_pass FOREIGN KEY (guest_pass_id, vehicle_id)
    REFERENCES guest_passes (guest_pass_id, vehicle_id),
  -- MySQL skips a composite FK when vehicle_id is NULL, so require it here
  CONSTRAINT ck_events_vehicle_known CHECK (vehicle_id IS NOT NULL
    OR (session_id IS NULL AND code_id IS NULL AND guest_pass_id IS NULL)),
  CONSTRAINT fk_events_guard FOREIGN KEY (guard_user_id)
    REFERENCES app_users (user_id),
  CONSTRAINT ck_events_override CHECK ((guard_user_id IS NULL) = (override_reason IS NULL)),
  CONSTRAINT ck_events_reject   CHECK ((result = 'REJECTED') = (reject_reason IS NOT NULL))
) ENGINE=InnoDB;

-- ---------------------------------------------------------------------
-- 6. Monitoring
-- ---------------------------------------------------------------------

-- Anomalies that need a human. One alert per session per type, except
-- MANUAL_OVERRIDE (a session may have an entry and an exit override).
-- When both session_id and event_id are set, the event must belong to that session
-- (composite FK; e.g. a DUPLICATE_ENTRY event records the already-open session).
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
                      (IF(alert_type = 'MANUAL_OVERRIDE', NULL, session_id)) STORED,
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

-- Admin changes. Append-only (triggers in triggers.sql).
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

-- ---------------------------------------------------------------------
-- 7. Integrity triggers that the rules above rely on
--    (append-only and audit triggers are in triggers.sql)
-- ---------------------------------------------------------------------
DELIMITER //

-- A vehicle row never changes owner; only NULL -> a person is allowed (guest vehicle registered).
CREATE TRIGGER trg_vehicles_owner_fixed
BEFORE UPDATE ON vehicles
FOR EACH ROW
BEGIN
  IF OLD.owner_person_id IS NOT NULL
     AND NOT (NEW.owner_person_id <=> OLD.owner_person_id) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'vehicles: owner cannot change; retire this row and insert a new one';
  END IF;
END//

-- Permits and access codes only for vehicles that have an owner.
CREATE TRIGGER trg_permits_owned
BEFORE INSERT ON permits
FOR EACH ROW
BEGIN
  IF (SELECT owner_person_id FROM vehicles WHERE vehicle_id = NEW.vehicle_id) IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permits: vehicle has no owner';
  END IF;
END//

-- Non-revoked permits of one vehicle must not overlap in time. The issuing procedure
-- locks the vehicle row first, so two concurrent issues are serialized; this is the backstop.
CREATE TRIGGER trg_permits_no_overlap_ins
BEFORE INSERT ON permits
FOR EACH ROW FOLLOWS trg_permits_owned
BEGIN
  IF NEW.status <> 'REVOKED' AND EXISTS (
       SELECT 1 FROM permits p
       WHERE p.vehicle_id = NEW.vehicle_id AND p.status <> 'REVOKED'
         AND p.valid_from < COALESCE(NEW.valid_until, '9999-12-31')
         AND NEW.valid_from < COALESCE(p.valid_until, '9999-12-31')) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'permits: overlaps another non-revoked permit of this vehicle';
  END IF;
END//

CREATE TRIGGER trg_permits_no_overlap_upd
BEFORE UPDATE ON permits
FOR EACH ROW
BEGIN
  IF NEW.status <> 'REVOKED' AND EXISTS (
       SELECT 1 FROM permits p
       WHERE p.vehicle_id = NEW.vehicle_id AND p.permit_id <> NEW.permit_id
         AND p.status <> 'REVOKED'
         AND p.valid_from < COALESCE(NEW.valid_until, '9999-12-31')
         AND NEW.valid_from < COALESCE(p.valid_until, '9999-12-31')) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'permits: overlaps another non-revoked permit of this vehicle';
  END IF;
END//

CREATE TRIGGER trg_access_codes_owned
BEFORE INSERT ON access_codes
FOR EACH ROW
BEGIN
  IF (SELECT owner_person_id FROM vehicles WHERE vehicle_id = NEW.vehicle_id) IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access_codes: vehicle has no owner';
  END IF;
END//

-- A policy used by any session keeps its rule; only status may change.
CREATE TRIGGER trg_policies_frozen
BEFORE UPDATE ON access_policies
FOR EACH ROW
BEGIN
  IF NOT (NEW.person_type_id <=> OLD.person_type_id AND NEW.vehicle_type_id <=> OLD.vehicle_type_id
          AND NEW.gate_id <=> OLD.gate_id AND NEW.time_from <=> OLD.time_from
          AND NEW.time_to <=> OLD.time_to AND NEW.action <=> OLD.action
          AND NEW.priority <=> OLD.priority AND NEW.max_dwell_minutes <=> OLD.max_dwell_minutes)
     AND EXISTS (SELECT 1 FROM parking_sessions WHERE policy_id = OLD.policy_id) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'access_policies: used by sessions; deactivate it and create a new policy';
  END IF;
END//

DELIMITER ;
