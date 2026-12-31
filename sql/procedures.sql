-- =====================================================================
-- CampusFlow — stored procedures (ERD v3.3)
-- Run after schema.sql (+ seed_minimal.sql):  mysql -u root campusflow < procedures.sql
-- Rules implemented here are listed in docs/ERD_schema.md
-- ("Rules enforced in procedures / triggers"); tests: test_procedures.py,
-- test_concurrency_procs.py.
--
-- Public procedures
--   Gate (camera / reader input, guard override)
--     sp_entry, sp_exit                       -> never SIGNAL for a refused scan:
--     sp_guard_override_entry / _exit            they log gate_events and return REJECTED
--   Owner (web)
--     sp_create_access_code, sp_revoke_access_code
--   Guard (web)
--     sp_issue_guest_pass
--   Admin (web)
--     sp_issue_permit, sp_set_permit_status, sp_register_vehicle, sp_assign_owner,
--     sp_transfer_vehicle, sp_lift_blacklist
--   Guard / admin (web)
--     sp_resolve_alert
--   Owner / guard / admin procedures SIGNAL SQLSTATE '45000' when they refuse,
--   and nothing is changed (one transaction, rolled back).
--
-- Conventions
--   * Every writer: COMMIT any caller transaction, READ COMMITTED, one transaction.
--     Lock order: vehicle row -> session -> code / permit / pass (same as scheduled events).
--     The vehicle row is always locked by PRIMARY KEY (see sp_lock_vehicle_by_plate).
--     The caller must have no pending writes on the connection: they would be committed here.
--     Work that must be atomic belongs in one procedure, not in several calls.
--   * Time = NOW(3), read once per call into v_now, BEFORE waiting for the vehicle lock: validity
--     is judged when the request arrived, not when the lock was obtained. Never call NOW() again
--     later in a procedure: inside a procedure it moves with every statement (it is fixed only
--     inside a function or trigger). Tests move the clock with SET TIMESTAMP.
--   * HMACs are computed by the app; no raw plate / card UID / code reaches the DB.
--   * Every procedure with a user parameter also requires it to equal @app_user_id, which
--     the backend sets on the connection for the logged-in user (fn_is_app_actor).
--   * Internal procedures (sp_gate_*_core, sp_lock_vehicle_by_plate) are not granted
--     to any role; the public ones run with SQL SECURITY DEFINER.
-- =====================================================================
USE campusflow;

-- ---------------------------------------------------------------------
-- cf_definer owns every function and procedure of this file, jobs.sql and views.sql. They run
-- with its rights, not the caller's and not root's: a mistake in one of them can reach only the
-- tables and actions below. The account is locked, so nobody can log in with it. It can neither
-- change the logs nor delete anything except a ban that has not started (sp_lift_blacklist).
-- Views, triggers and fn_audit_actor stay with the account that loads the files (root).
-- UPDATE is also what SELECT ... FOR UPDATE needs.
-- ---------------------------------------------------------------------
CREATE USER IF NOT EXISTS 'cf_definer'@'localhost' ACCOUNT LOCK;
ALTER USER 'cf_definer'@'localhost' ACCOUNT LOCK;
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'cf_definer'@'localhost';
GRANT EXECUTE ON campusflow.* TO 'cf_definer'@'localhost';                 -- they call each other
GRANT SELECT ON campusflow.person_types    TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.persons         TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.app_users       TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.vehicle_types   TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.cards           TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.gates           TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.gate_lanes      TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.access_policies TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.vehicles         TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.permits          TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.access_codes     TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.guest_passes     TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.parking_sessions TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.alerts           TO 'cf_definer'@'localhost';
GRANT SELECT, UPDATE, DELETE ON campusflow.blacklist        TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT ON campusflow.gate_events              TO 'cf_definer'@'localhost';
GRANT INSERT ON campusflow.audit_logs                       TO 'cf_definer'@'localhost';

DROP FUNCTION  IF EXISTS fn_user_has_role;
DROP FUNCTION  IF EXISTS fn_is_app_actor;
DROP PROCEDURE IF EXISTS sp_lock_vehicle_by_plate;
DROP PROCEDURE IF EXISTS sp_gate_entry_core;
DROP PROCEDURE IF EXISTS sp_gate_exit_core;
DROP PROCEDURE IF EXISTS sp_entry;
DROP PROCEDURE IF EXISTS sp_exit;
DROP PROCEDURE IF EXISTS sp_guard_override_entry;
DROP PROCEDURE IF EXISTS sp_guard_override_exit;
DROP PROCEDURE IF EXISTS sp_create_access_code;
DROP PROCEDURE IF EXISTS sp_revoke_access_code;
DROP PROCEDURE IF EXISTS sp_issue_guest_pass;
DROP PROCEDURE IF EXISTS sp_issue_permit;
DROP PROCEDURE IF EXISTS sp_assign_owner;
DROP PROCEDURE IF EXISTS sp_transfer_vehicle;
DROP PROCEDURE IF EXISTS sp_register_vehicle;
DROP PROCEDURE IF EXISTS sp_set_permit_status;
DROP PROCEDURE IF EXISTS sp_lift_blacklist;
DROP PROCEDURE IF EXISTS sp_resolve_alert;

DELIMITER //

-- ---------------------------------------------------------------------
-- Helpers
-- ---------------------------------------------------------------------

-- TRUE when user_id is an active account with this role whose person is ACTIVE.
CREATE DEFINER = 'cf_definer'@'localhost' FUNCTION fn_user_has_role(p_user_id INT UNSIGNED, p_role VARCHAR(10))
RETURNS BOOLEAN
READS SQL DATA
BEGIN
  RETURN EXISTS (SELECT 1 FROM app_users u JOIN persons p ON p.person_id = u.person_id
                 WHERE u.user_id = p_user_id AND u.role = p_role
                   AND u.is_active AND p.status = 'ACTIVE');
END//

-- TRUE when the application declared this user as the caller of the request
-- (SET @app_user_id = <logged-in user> on the connection; docs: security plan §3.4).
-- Stops a backend bug from acting with another user's id.
CREATE DEFINER = 'cf_definer'@'localhost' FUNCTION fn_is_app_actor(p_user_id INT UNSIGNED)
RETURNS BOOLEAN
NOT DETERMINISTIC
READS SQL DATA
BEGIN
  RETURN @app_user_id IS NOT NULL AND p_user_id IS NOT NULL AND @app_user_id = p_user_id;
END//

-- Find and lock the ACTIVE vehicle row of a plate. Locks by PRIMARY KEY, like every other
-- writer (sp_transfer_vehicle, sp_issue_permit ...): locking through the active_plate index
-- would take index and row locks in the opposite order and can deadlock with a sale (test C11).
-- If the row was retired while we waited (sale committed), look the plate up again: the
-- new owner's row is the one to use. No row -> p_vehicle_id NULL, nothing locked.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_lock_vehicle_by_plate(IN p_plate_hmac BINARY(32),
                                          OUT p_vehicle_id INT UNSIGNED,
                                          OUT p_owner_id INT UNSIGNED,
                                          OUT p_vehicle_type_id TINYINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_id INT UNSIGNED;
  DECLARE v_status VARCHAR(10);
  DECLARE v_plate BINARY(32);
  DECLARE v_try TINYINT DEFAULT 0;
  SET p_vehicle_id = NULL, p_owner_id = NULL, p_vehicle_type_id = NULL;
  find: WHILE p_plate_hmac IS NOT NULL AND v_try < 3 DO
    SET v_try = v_try + 1, v_id = NULL, v_status = NULL;
    SELECT vehicle_id INTO v_id FROM vehicles WHERE active_plate = p_plate_hmac;   -- no lock
    IF v_id IS NULL THEN LEAVE find; END IF;
    SELECT status, plate_hmac, owner_person_id, vehicle_type_id
      INTO v_status, v_plate, p_owner_id, p_vehicle_type_id
    FROM vehicles WHERE vehicle_id = v_id FOR UPDATE;
    IF v_status = 'ACTIVE' AND v_plate = p_plate_hmac THEN
      SET p_vehicle_id = v_id;
      LEAVE find;
    END IF;
    SET p_owner_id = NULL, p_vehicle_type_id = NULL;     -- retired meanwhile: try again
  END WHILE;
END//

-- ---------------------------------------------------------------------
-- Entry (shared by sp_entry and sp_guard_override_entry)
-- Check order: lane direction -> gate / lane ACTIVE -> blacklist (by plate, all rows)
--   -> vehicle known -> no open session -> credential -> owner ACTIVE -> permit -> policy.
-- Override replaces only the credential check: blacklist, owner status, permit, open
-- session and policy still apply (decision §9.12: blacklisted vehicles cannot be overridden).
-- ---------------------------------------------------------------------
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_gate_entry_core(
  IN  p_request_id      VARCHAR(64),
  IN  p_lane_id         SMALLINT UNSIGNED,
  IN  p_plate_hmac      BINARY(32),          -- NULL = plate not read
  IN  p_card_uid_hmac   BINARY(32),          -- NULL = no card
  IN  p_code_hmac       BINARY(32),          -- NULL = no QR code
  IN  p_guard_user_id   INT UNSIGNED,        -- NULL = automatic
  IN  p_override_reason VARCHAR(255),
  OUT p_result          VARCHAR(10),
  OUT p_reject_reason   VARCHAR(40),
  OUT p_session_id      BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_gate_id SMALLINT UNSIGNED DEFAULT NULL;
  DECLARE v_lane_dir, v_lane_status, v_gate_status VARCHAR(10);
  DECLARE v_vehicle_id, v_owner_id INT UNSIGNED DEFAULT NULL;
  DECLARE v_vtype TINYINT UNSIGNED;
  DECLARE v_is_electric BOOLEAN DEFAULT FALSE;
  DECLARE v_campus_service VARCHAR(20) DEFAULT 'NONE';
  DECLARE v_open_session BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_card_id, v_card_person INT UNSIGNED DEFAULT NULL;
  DECLARE v_card_status, v_card_person_status VARCHAR(10);
  DECLARE v_code_id, v_code_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_code_type VARCHAR(5);
  DECLARE v_code_used, v_code_revoked, v_code_expires DATETIME(3);
  DECLARE v_event_code INT UNSIGNED DEFAULT NULL;      -- gate_events.code_id
  DECLARE v_pass_id INT UNSIGNED DEFAULT NULL;
  DECLARE v_pass_type TINYINT UNSIGNED;
  DECLARE v_permit_id INT UNSIGNED DEFAULT NULL;
  DECLARE v_owner_status VARCHAR(10) DEFAULT NULL;
  DECLARE v_ptype TINYINT UNSIGNED DEFAULT NULL;
  DECLARE v_policy_id SMALLINT UNSIGNED DEFAULT NULL;
  DECLARE v_policy_action VARCHAR(5) DEFAULT NULL;
  DECLARE v_dwell INT UNSIGNED DEFAULT NULL;
  DECLARE v_reason VARCHAR(40) DEFAULT NULL;
  DECLARE v_blacklist_alert BOOLEAN DEFAULT FALSE;
  DECLARE v_event_id BIGINT UNSIGNED;
  DECLARE v_new_session BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_msg TEXT;
  DECLARE v_fp, v_seen_fp BINARY(32) DEFAULT NULL;   -- request fingerprint

  -- Same request_id raced in from two connections: the loser returns the winner's result.
  DECLARE EXIT HANDLER FOR 1062
  BEGIN
    GET STACKED DIAGNOSTICS CONDITION 1 v_msg = MESSAGE_TEXT;
    ROLLBACK;
    SET p_result = NULL;
    SELECT result, reject_reason, session_id, request_fingerprint
      INTO p_result, p_reject_reason, p_session_id, v_seen_fp
    FROM gate_events WHERE request_id = p_request_id;
    IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
      SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
    END IF;
    IF p_result IS NULL THEN
      SIGNAL SQLSTATE '23000' SET MESSAGE_TEXT = v_msg;
    END IF;
  END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_result = NULL, p_reject_reason = NULL, p_session_id = NULL;

  -- Override: check the caller before anything else, so that a replay of an old request is
  -- also refused without a valid actor (no actor, another guard, a deactivated account).
  IF p_guard_user_id IS NOT NULL THEN
    IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: caller is not an active GUARD account';
    END IF;
    IF NOT fn_is_app_actor(p_guard_user_id) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: caller does not match @app_user_id';
    END IF;
    IF p_override_reason IS NULL OR TRIM(p_override_reason) = '' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: a reason is required';
    END IF;
  END IF;

  -- Fingerprint of everything the gate sent: a retry must send exactly the same request.
  SET v_fp = UNHEX(SHA2(CONCAT_WS('|', 'IN', p_lane_id,
      COALESCE(HEX(p_plate_hmac), '-'), COALESCE(HEX(p_card_uid_hmac), '-'),
      COALESCE(HEX(p_code_hmac), '-'), COALESCE(p_guard_user_id, '-'),
      COALESCE(p_override_reason, '-')), 256));

  -- Idempotent retry (FR6): already processed -> same answer, nothing written.
  -- Same request_id with different content -> REJECTED / REQUEST_CONFLICT, nothing written
  -- (the id is already taken; the gate must send a new one).
  SELECT result, reject_reason, session_id, request_fingerprint
    INTO p_result, p_reject_reason, p_session_id, v_seen_fp
  FROM gate_events WHERE request_id = p_request_id;
  IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
    SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
  END IF;

  IF p_result IS NULL THEN
    COMMIT;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_now = NOW(3);

    SELECT l.gate_id, l.direction, l.status, g.status
      INTO v_gate_id, v_lane_dir, v_lane_status, v_gate_status
    FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id WHERE l.lane_id = p_lane_id;
    IF v_gate_id IS NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'entry: unknown lane_id';
    END IF;

    -- 1. vehicle row first (lock order), then everything else
    CALL sp_lock_vehicle_by_plate(p_plate_hmac, v_vehicle_id, v_owner_id, v_vtype);
    IF v_vehicle_id IS NOT NULL THEN
      SELECT is_electric, campus_service INTO v_is_electric, v_campus_service
        FROM vehicles WHERE vehicle_id = v_vehicle_id;
    END IF;

    -- a retry that waited on our lock may have been answered meanwhile
    SELECT result, reject_reason, session_id, request_fingerprint
      INTO p_result, p_reject_reason, p_session_id, v_seen_fp
    FROM gate_events WHERE request_id = p_request_id;
    IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
      SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
    END IF;
  END IF;

  IF p_result IS NOT NULL THEN
    COMMIT;
  ELSE
    -- 2. session, then credentials (lock order)
    IF v_vehicle_id IS NOT NULL THEN
      SELECT session_id INTO v_open_session FROM parking_sessions
      WHERE vehicle_id = v_vehicle_id AND open_flag = 1 FOR UPDATE;
    END IF;
    IF p_card_uid_hmac IS NOT NULL THEN
      SELECT c.card_id, c.person_id, c.status, p.status
        INTO v_card_id, v_card_person, v_card_status, v_card_person_status
      FROM cards c JOIN persons p ON p.person_id = c.person_id
      WHERE c.card_uid_hmac = p_card_uid_hmac;
    ELSEIF p_code_hmac IS NOT NULL THEN
      SELECT code_id, vehicle_id, code_type, used_at, revoked_at, expires_at
        INTO v_code_id, v_code_vehicle, v_code_type, v_code_used, v_code_revoked,
             v_code_expires
      FROM access_codes WHERE code_hmac = p_code_hmac FOR UPDATE;
      IF v_code_id IS NOT NULL AND v_code_vehicle <=> v_vehicle_id THEN
        SET v_event_code = v_code_id;
      END IF;
    END IF;
    -- guest pass: recognised by plate, only for a vehicle with no owner; newest unused one
    IF v_vehicle_id IS NOT NULL AND v_owner_id IS NULL AND p_guard_user_id IS NULL
       AND p_card_uid_hmac IS NULL AND p_code_hmac IS NULL THEN
      SELECT gp.guest_pass_id, gp.person_type_id INTO v_pass_id, v_pass_type
      FROM guest_passes gp
      WHERE gp.vehicle_id = v_vehicle_id AND gp.status = 'ACTIVE' AND gp.valid_until > v_now
        AND NOT EXISTS (SELECT 1 FROM parking_sessions s WHERE s.guest_pass_id = gp.guest_pass_id)
      ORDER BY gp.issued_at DESC, gp.guest_pass_id DESC LIMIT 1 FOR UPDATE;
    END IF;

    -- 3. decide
    checks: BEGIN
      IF v_lane_dir <> 'IN' THEN SET v_reason = 'WRONG_DIRECTION'; LEAVE checks; END IF;
      IF v_gate_status <> 'ACTIVE' THEN SET v_reason = 'GATE_INACTIVE'; LEAVE checks; END IF;
      IF v_lane_status <> 'ACTIVE' THEN SET v_reason = 'LANE_INACTIVE'; LEAVE checks; END IF;

      IF p_plate_hmac IS NOT NULL AND EXISTS (
           SELECT 1 FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id
           WHERE v.plate_hmac = p_plate_hmac AND b.valid_from <= v_now
             AND (b.valid_until IS NULL OR b.valid_until > v_now)) THEN
        SET v_reason = 'BLACKLISTED';
        -- at most one unresolved BLACKLIST_HIT per plate (assumption 7)
        SET v_blacklist_alert = v_vehicle_id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM alerts a JOIN gate_events e ON e.event_id = a.event_id
                                 JOIN vehicles v ON v.vehicle_id = e.vehicle_id
          WHERE a.alert_type = 'BLACKLIST_HIT' AND a.resolved_at IS NULL
            AND v.plate_hmac = p_plate_hmac);
        LEAVE checks;
      END IF;

      IF v_vehicle_id IS NULL THEN SET v_reason = 'UNKNOWN_VEHICLE'; LEAVE checks; END IF;
      IF v_open_session IS NOT NULL THEN SET v_reason = 'DUPLICATE_ENTRY'; LEAVE checks; END IF;

      -- credential
      IF p_guard_user_id IS NOT NULL THEN
        -- manual entry only for registered vehicles; guests get a guest pass instead
        IF v_owner_id IS NULL THEN SET v_reason = 'PERMIT_INVALID'; LEAVE checks; END IF;
      ELSEIF p_card_uid_hmac IS NOT NULL THEN
        IF v_card_id IS NULL THEN SET v_reason = 'UNKNOWN_CARD'; LEAVE checks; END IF;
        IF v_card_status <> 'ACTIVE' OR v_card_person_status <> 'ACTIVE'
           OR NOT (v_card_person <=> v_owner_id) THEN
          SET v_reason = 'CARD_INVALID'; LEAVE checks;
        END IF;
      ELSEIF p_code_hmac IS NOT NULL THEN
        IF v_code_id IS NULL THEN
          SET v_reason = 'UNKNOWN_CODE'; LEAVE checks;
        END IF;
        IF v_code_vehicle <> v_vehicle_id THEN
          SET v_reason = 'CODE_MISMATCH'; LEAVE checks;
        END IF;
        IF v_code_type <> 'ENTRY' THEN SET v_reason = 'CODE_WRONG_TYPE'; LEAVE checks; END IF;
        IF v_code_used IS NOT NULL THEN SET v_reason = 'CODE_USED'; LEAVE checks; END IF;
        IF v_code_revoked IS NOT NULL THEN
          -- revoked after it had expired (cleanup event, new code): the reason stays CODE_EXPIRED
          SET v_reason = IF(v_code_revoked >= v_code_expires, 'CODE_EXPIRED', 'CODE_REVOKED');
          LEAVE checks;
        END IF;
        IF v_code_expires <= v_now THEN SET v_reason = 'CODE_EXPIRED'; LEAVE checks; END IF;
      ELSEIF v_owner_id IS NOT NULL THEN
        SET v_reason = 'NO_CREDENTIAL'; LEAVE checks;
      ELSE
        IF v_pass_id IS NULL THEN SET v_reason = 'PASS_INVALID'; LEAVE checks; END IF;
      END IF;

      -- authorization: owner ACTIVE and owner's permit valid now (card, code, override),
      -- or the guest pass
      IF v_pass_id IS NULL THEN
        SELECT person_type_id, status INTO v_ptype, v_owner_status
        FROM persons WHERE person_id = v_owner_id;
        IF v_owner_status <> 'ACTIVE' THEN SET v_reason = 'OWNER_INACTIVE'; LEAVE checks; END IF;
        SELECT permit_id INTO v_permit_id FROM permits
        WHERE vehicle_id = v_vehicle_id AND status = 'ACTIVE' AND valid_from <= v_now
          AND (valid_until IS NULL OR valid_until > v_now);
        IF v_permit_id IS NULL THEN SET v_reason = 'PERMIT_INVALID'; LEAVE checks; END IF;
      ELSE
        SET v_ptype = v_pass_type;
      END IF;

      IF v_now >= '2027-01-04 00:00:00' AND v_campus_service <> 'NONE' AND NOT v_is_electric THEN
        SET v_reason = 'SERVICE_NOT_ELECTRIC'; LEAVE checks;
      END IF;

      -- access policy (same query as policy_select.sql). FOR SHARE: an uncommitted edit of a
      -- policy is waited for, and nobody can edit the chosen one until this session is
      -- committed; then trg_policies_frozen protects it. Without the lock the session could
      -- keep a max_dwell_minutes that its policy no longer has (test C15).
      SELECT policy_id, action, max_dwell_minutes INTO v_policy_id, v_policy_action, v_dwell
      FROM access_policies
      WHERE status = 'ACTIVE'
        AND (person_type_id  IS NULL OR person_type_id  = v_ptype)
        AND (vehicle_type_id IS NULL OR vehicle_type_id = v_vtype)
        AND (gate_id         IS NULL OR gate_id         = v_gate_id)
        AND (time_from IS NULL
             OR (time_from < time_to AND TIME(v_now) >= time_from AND TIME(v_now) < time_to)
             OR (time_from > time_to AND (TIME(v_now) >= time_from OR TIME(v_now) < time_to)))
      ORDER BY priority DESC, (action = 'DENY') DESC,
               ((person_type_id IS NOT NULL) + (vehicle_type_id IS NOT NULL)
                + (gate_id IS NOT NULL)) DESC,
               policy_id ASC
      LIMIT 1 FOR SHARE;
      IF v_policy_action = 'DENY' THEN SET v_reason = 'POLICY_DENY'; LEAVE checks; END IF;
    END checks;

    -- 4. write
    IF v_reason IS NULL THEN
      INSERT INTO parking_sessions
        (vehicle_id, permit_id, guest_pass_id, entry_card_id, entry_code_id, entry_lane_id,
         policy_id, applied_person_type_id, applied_max_dwell_minutes, entry_time)
      VALUES
        (v_vehicle_id, v_permit_id, v_pass_id,
         IF(p_guard_user_id IS NULL, v_card_id, NULL), IF(p_guard_user_id IS NULL, v_code_id, NULL),
         p_lane_id, v_policy_id, v_ptype, v_dwell, v_now);
      SET v_new_session = LAST_INSERT_ID();
      IF p_guard_user_id IS NULL AND v_code_id IS NOT NULL THEN
        UPDATE access_codes SET used_at = v_now WHERE code_id = v_code_id;
      END IF;
      -- a session that opens (by any means) revokes the vehicle's valid ENTRY code
      UPDATE access_codes SET revoked_at = v_now
      WHERE vehicle_id = v_vehicle_id AND valid_flag = 1 AND code_type = 'ENTRY';
    END IF;

    INSERT INTO gate_events
      (request_id, lane_id, vehicle_id, session_id, card_id, code_id,
       guest_pass_id, guard_user_id, direction, result, reject_reason, override_reason, event_time,
       request_fingerprint)
    VALUES
      (p_request_id, p_lane_id, v_vehicle_id,
       COALESCE(v_new_session, IF(v_reason = 'DUPLICATE_ENTRY', v_open_session, NULL)),
       v_card_id, IF(v_vehicle_id IS NULL, NULL, v_event_code),
       IF(v_vehicle_id IS NULL, NULL, v_pass_id),
       p_guard_user_id, 'IN', IF(v_reason IS NULL, 'ACCEPTED', 'REJECTED'), v_reason,
       IF(p_guard_user_id IS NULL, NULL, p_override_reason), v_now, v_fp);
    SET v_event_id = LAST_INSERT_ID();

    IF v_reason IS NULL AND p_guard_user_id IS NOT NULL THEN
      INSERT INTO alerts (session_id, event_id, alert_type, created_at)
      VALUES (v_new_session, v_event_id, 'MANUAL_OVERRIDE', v_now);
    ELSEIF v_reason = 'DUPLICATE_ENTRY' AND NOT EXISTS (
             SELECT 1 FROM alerts WHERE session_id = v_open_session AND alert_type = 'DUPLICATE_ENTRY') THEN
      INSERT INTO alerts (session_id, event_id, alert_type, created_at)
      VALUES (v_open_session, v_event_id, 'DUPLICATE_ENTRY', v_now);
    ELSEIF v_blacklist_alert THEN
      INSERT INTO alerts (event_id, alert_type, created_at) VALUES (v_event_id, 'BLACKLIST_HIT', v_now);
    END IF;

    COMMIT;
    SET p_result = IF(v_reason IS NULL, 'ACCEPTED', 'REJECTED'),
        p_reject_reason = v_reason,
        p_session_id = COALESCE(v_new_session, IF(v_reason = 'DUPLICATE_ENTRY', v_open_session, NULL));
  END IF;
END//

-- ---------------------------------------------------------------------
-- Exit (shared by sp_exit and sp_guard_override_exit)
-- Check order: lane direction -> gate / lane ACTIVE -> vehicle known -> open session
--   -> credential. Exit does NOT check blacklist, policy or validity windows; it does
--   reject REVOKED / SUSPENDED credentials (decision §9.10). A guard override lets the
--   vehicle out whatever its credentials; with no open session it is only logged.
-- ---------------------------------------------------------------------
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_gate_exit_core(
  IN  p_request_id      VARCHAR(64),
  IN  p_lane_id         SMALLINT UNSIGNED,
  IN  p_plate_hmac      BINARY(32),
  IN  p_card_uid_hmac   BINARY(32),
  IN  p_code_hmac       BINARY(32),
  IN  p_guard_user_id   INT UNSIGNED,
  IN  p_override_reason VARCHAR(255),
  OUT p_result          VARCHAR(10),
  OUT p_reject_reason   VARCHAR(40),
  OUT p_session_id      BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_gate_id SMALLINT UNSIGNED DEFAULT NULL;
  DECLARE v_lane_dir, v_lane_status, v_gate_status VARCHAR(10);
  DECLARE v_vehicle_id, v_owner_id INT UNSIGNED DEFAULT NULL;
  DECLARE v_vtype TINYINT UNSIGNED;
  DECLARE v_session BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_s_permit, v_s_pass INT UNSIGNED DEFAULT NULL;
  DECLARE v_s_entry DATETIME(3);
  DECLARE v_exit DATETIME(3);                          -- end of the session, >= its entry time
  DECLARE v_permit_status VARCHAR(10);
  DECLARE v_pass_status VARCHAR(10);
  DECLARE v_pass_until DATETIME(3);
  DECLARE v_card_id, v_card_person INT UNSIGNED DEFAULT NULL;
  DECLARE v_card_status, v_card_person_status VARCHAR(10);
  DECLARE v_code_id, v_code_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_code_type VARCHAR(5);
  DECLARE v_code_used, v_code_revoked, v_code_expires, v_code_created DATETIME(3);
  DECLARE v_event_code INT UNSIGNED DEFAULT NULL;
  DECLARE v_use_code INT UNSIGNED DEFAULT NULL;        -- code consumed by this exit
  DECLARE v_reason VARCHAR(40) DEFAULT NULL;
  DECLARE v_expired_pass BOOLEAN DEFAULT FALSE;
  DECLARE v_event_id BIGINT UNSIGNED;
  DECLARE v_msg TEXT;
  DECLARE v_fp, v_seen_fp BINARY(32) DEFAULT NULL;   -- request fingerprint

  DECLARE EXIT HANDLER FOR 1062
  BEGIN
    GET STACKED DIAGNOSTICS CONDITION 1 v_msg = MESSAGE_TEXT;
    ROLLBACK;
    SET p_result = NULL;
    SELECT result, reject_reason, session_id, request_fingerprint
      INTO p_result, p_reject_reason, p_session_id, v_seen_fp
    FROM gate_events WHERE request_id = p_request_id;
    IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
      SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
    END IF;
    IF p_result IS NULL THEN
      SIGNAL SQLSTATE '23000' SET MESSAGE_TEXT = v_msg;
    END IF;
  END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_result = NULL, p_reject_reason = NULL, p_session_id = NULL;

  -- Override: check the caller before anything else, so that a replay of an old request is
  -- also refused without a valid actor (no actor, another guard, a deactivated account).
  IF p_guard_user_id IS NOT NULL THEN
    IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: caller is not an active GUARD account';
    END IF;
    IF NOT fn_is_app_actor(p_guard_user_id) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: caller does not match @app_user_id';
    END IF;
    IF p_override_reason IS NULL OR TRIM(p_override_reason) = '' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'override: a reason is required';
    END IF;
  END IF;

  -- Fingerprint of everything the gate sent: a retry must send exactly the same request.
  SET v_fp = UNHEX(SHA2(CONCAT_WS('|', 'OUT', p_lane_id,
      COALESCE(HEX(p_plate_hmac), '-'), COALESCE(HEX(p_card_uid_hmac), '-'),
      COALESCE(HEX(p_code_hmac), '-'), COALESCE(p_guard_user_id, '-'),
      COALESCE(p_override_reason, '-')), 256));
  -- Idempotent retry: same answer, nothing written; same id with other content -> REQUEST_CONFLICT.
  SELECT result, reject_reason, session_id, request_fingerprint
    INTO p_result, p_reject_reason, p_session_id, v_seen_fp
  FROM gate_events WHERE request_id = p_request_id;
  IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
    SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
  END IF;

  IF p_result IS NULL THEN
    COMMIT;
    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SET v_now = NOW(3);

    SELECT l.gate_id, l.direction, l.status, g.status
      INTO v_gate_id, v_lane_dir, v_lane_status, v_gate_status
    FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id WHERE l.lane_id = p_lane_id;
    IF v_gate_id IS NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'exit: unknown lane_id';
    END IF;

    CALL sp_lock_vehicle_by_plate(p_plate_hmac, v_vehicle_id, v_owner_id, v_vtype);
    SELECT result, reject_reason, session_id, request_fingerprint
      INTO p_result, p_reject_reason, p_session_id, v_seen_fp
    FROM gate_events WHERE request_id = p_request_id;
    IF p_result IS NOT NULL AND NOT (v_seen_fp <=> v_fp) THEN   -- same id, other request
      SET p_result = 'REJECTED', p_reject_reason = 'REQUEST_CONFLICT', p_session_id = NULL;
    END IF;
  END IF;

  IF p_result IS NOT NULL THEN
    COMMIT;
  ELSE
    IF v_vehicle_id IS NOT NULL THEN
      SELECT session_id, permit_id, guest_pass_id, entry_time
        INTO v_session, v_s_permit, v_s_pass, v_s_entry
      FROM parking_sessions WHERE vehicle_id = v_vehicle_id AND open_flag = 1 FOR UPDATE;
      -- v_now was read before waiting for the lock: an exit that started before the entry
      -- committed must not end the session before it began (ck_sessions_times). Only the state
      -- changes (exit_time, used_at, revoked_at) use v_exit; the checks and the log keep v_now.
      SET v_exit = GREATEST(v_now, COALESCE(v_s_entry, v_now));
    END IF;
    IF p_card_uid_hmac IS NOT NULL THEN
      SELECT c.card_id, c.person_id, c.status, p.status
        INTO v_card_id, v_card_person, v_card_status, v_card_person_status
      FROM cards c JOIN persons p ON p.person_id = c.person_id
      WHERE c.card_uid_hmac = p_card_uid_hmac;
    ELSEIF p_code_hmac IS NOT NULL THEN
      SELECT code_id, vehicle_id, code_type, used_at, revoked_at, expires_at, created_at
        INTO v_code_id, v_code_vehicle, v_code_type, v_code_used, v_code_revoked,
             v_code_expires, v_code_created
      FROM access_codes WHERE code_hmac = p_code_hmac FOR UPDATE;
      IF v_code_id IS NOT NULL AND v_code_vehicle <=> v_vehicle_id THEN
        SET v_event_code = v_code_id;
      END IF;
    END IF;
    IF v_s_permit IS NOT NULL THEN
      SELECT status INTO v_permit_status FROM permits WHERE permit_id = v_s_permit;
    END IF;
    IF v_s_pass IS NOT NULL THEN
      SELECT status, valid_until INTO v_pass_status, v_pass_until
      FROM guest_passes WHERE guest_pass_id = v_s_pass FOR UPDATE;
    END IF;

    checks: BEGIN
      IF v_lane_dir <> 'OUT' THEN SET v_reason = 'WRONG_DIRECTION'; LEAVE checks; END IF;
      IF v_gate_status <> 'ACTIVE' THEN SET v_reason = 'GATE_INACTIVE'; LEAVE checks; END IF;
      IF v_lane_status <> 'ACTIVE' THEN SET v_reason = 'LANE_INACTIVE'; LEAVE checks; END IF;
      IF v_vehicle_id IS NULL THEN SET v_reason = 'UNKNOWN_VEHICLE'; LEAVE checks; END IF;

      IF p_guard_user_id IS NOT NULL THEN
        LEAVE checks;                                   -- override: no credential check
      END IF;
      IF v_session IS NULL THEN SET v_reason = 'NO_OPEN_SESSION'; LEAVE checks; END IF;

      IF p_card_uid_hmac IS NOT NULL THEN
        IF v_card_id IS NULL THEN SET v_reason = 'UNKNOWN_CARD'; LEAVE checks; END IF;
        IF v_card_status <> 'ACTIVE' OR v_card_person_status <> 'ACTIVE'
           OR NOT (v_card_person <=> v_owner_id) THEN
          SET v_reason = 'CARD_INVALID'; LEAVE checks;
        END IF;
        IF v_s_permit IS NOT NULL AND v_permit_status <> 'ACTIVE' THEN
          SET v_reason = 'PERMIT_INVALID'; LEAVE checks;
        END IF;
      ELSEIF p_code_hmac IS NOT NULL THEN
        IF v_code_id IS NULL THEN
          SET v_reason = 'UNKNOWN_CODE'; LEAVE checks;
        END IF;
        IF v_code_vehicle <> v_vehicle_id THEN
          SET v_reason = 'CODE_MISMATCH'; LEAVE checks;
        END IF;
        IF v_code_type <> 'EXIT' THEN SET v_reason = 'CODE_WRONG_TYPE'; LEAVE checks; END IF;
        IF v_code_used IS NOT NULL THEN SET v_reason = 'CODE_USED'; LEAVE checks; END IF;
        IF v_code_revoked IS NOT NULL THEN
          -- revoked after it had expired (cleanup event, new code): the reason stays CODE_EXPIRED
          SET v_reason = IF(v_code_revoked >= v_code_expires, 'CODE_EXPIRED', 'CODE_REVOKED');
          LEAVE checks;
        END IF;
        IF v_code_expires <= v_now THEN SET v_reason = 'CODE_EXPIRED'; LEAVE checks; END IF;
        IF v_code_created < v_s_entry THEN SET v_reason = 'CREDENTIAL_MISMATCH'; LEAVE checks; END IF;
        IF v_s_permit IS NULL OR v_permit_status <> 'ACTIVE' THEN
          SET v_reason = 'PERMIT_INVALID'; LEAVE checks;
        END IF;
        SET v_use_code = v_code_id;
      ELSEIF v_s_pass IS NOT NULL THEN
        IF v_pass_status <> 'ACTIVE' THEN SET v_reason = 'PASS_INVALID'; LEAVE checks; END IF;
        -- expired pass: exit allowed, EXPIRED_PASS alert (once per session)
        SET v_expired_pass = v_pass_until <= v_now;
      ELSE
        SET v_reason = 'NO_CREDENTIAL'; LEAVE checks;
      END IF;
    END checks;

    IF v_reason IS NULL AND v_session IS NOT NULL THEN
      UPDATE parking_sessions
      SET exit_time = v_exit, exit_lane_id = p_lane_id, exit_code_id = v_use_code
      WHERE session_id = v_session;
      IF v_use_code IS NOT NULL THEN
        UPDATE access_codes SET used_at = v_exit WHERE code_id = v_use_code;
      END IF;
      -- a session that closes (by any means) revokes the vehicle's valid EXIT code
      UPDATE access_codes SET revoked_at = v_exit
      WHERE vehicle_id = v_vehicle_id AND valid_flag = 1 AND code_type = 'EXIT';
    END IF;

    INSERT INTO gate_events
      (request_id, lane_id, vehicle_id, session_id, card_id, code_id,
       guest_pass_id, guard_user_id, direction, result, reject_reason, override_reason, event_time,
       request_fingerprint)
    VALUES
      (p_request_id, p_lane_id, v_vehicle_id, v_session, v_card_id,
       IF(v_vehicle_id IS NULL, NULL, v_event_code),
       IF(p_card_uid_hmac IS NULL AND p_code_hmac IS NULL, v_s_pass, NULL),
       p_guard_user_id, 'OUT', IF(v_reason IS NULL, 'ACCEPTED', 'REJECTED'), v_reason,
       IF(p_guard_user_id IS NULL, NULL, p_override_reason), v_now, v_fp);
    SET v_event_id = LAST_INSERT_ID();

    IF v_reason IS NULL AND p_guard_user_id IS NOT NULL THEN
      INSERT INTO alerts (session_id, event_id, alert_type, created_at)
      VALUES (v_session, v_event_id, 'MANUAL_OVERRIDE', v_now);
    END IF;
    IF v_reason = 'NO_OPEN_SESSION' THEN
      INSERT INTO alerts (event_id, alert_type, created_at)
      VALUES (v_event_id, 'EXIT_WITHOUT_SESSION', v_now);
    END IF;
    IF v_reason IS NULL AND v_expired_pass AND NOT EXISTS (
         SELECT 1 FROM alerts WHERE session_id = v_session AND alert_type = 'EXPIRED_PASS') THEN
      INSERT INTO alerts (session_id, event_id, alert_type, created_at)
      VALUES (v_session, v_event_id, 'EXPIRED_PASS', v_now);
    END IF;

    COMMIT;
    SET p_result = IF(v_reason IS NULL, 'ACCEPTED', 'REJECTED'),
        p_reject_reason = v_reason, p_session_id = v_session;
  END IF;
END//

-- ---------------------------------------------------------------------
-- Public gate procedures
-- ---------------------------------------------------------------------

-- Camera + reader at an IN lane. Give a card OR a code (card wins if both);
-- neither = guest pass by plate (vehicles with no owner).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_entry(
  IN p_request_id VARCHAR(64), IN p_lane_id SMALLINT UNSIGNED, IN p_plate_hmac BINARY(32),
  IN p_card_uid_hmac BINARY(32), IN p_code_hmac BINARY(32),
  OUT p_result VARCHAR(10), OUT p_reject_reason VARCHAR(40), OUT p_session_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  CALL sp_gate_entry_core(p_request_id, p_lane_id, p_plate_hmac, p_card_uid_hmac, p_code_hmac,
                          NULL, NULL, p_result, p_reject_reason, p_session_id);
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_exit(
  IN p_request_id VARCHAR(64), IN p_lane_id SMALLINT UNSIGNED, IN p_plate_hmac BINARY(32),
  IN p_card_uid_hmac BINARY(32), IN p_code_hmac BINARY(32),
  OUT p_result VARCHAR(10), OUT p_reject_reason VARCHAR(40), OUT p_session_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  CALL sp_gate_exit_core(p_request_id, p_lane_id, p_plate_hmac, p_card_uid_hmac, p_code_hmac,
                         NULL, NULL, p_result, p_reject_reason, p_session_id);
END//

-- Guard lets a registered vehicle in without a credential (valid permit still required;
-- blacklist, open session and policy still checked). Raises MANUAL_OVERRIDE.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_guard_override_entry(
  IN p_request_id VARCHAR(64), IN p_lane_id SMALLINT UNSIGNED, IN p_plate_hmac BINARY(32),
  IN p_guard_user_id INT UNSIGNED, IN p_override_reason VARCHAR(255),
  OUT p_result VARCHAR(10), OUT p_reject_reason VARCHAR(40), OUT p_session_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  CALL sp_gate_entry_core(p_request_id, p_lane_id, p_plate_hmac, NULL, NULL,
                          p_guard_user_id, p_override_reason, p_result, p_reject_reason, p_session_id);
END//

-- Guard lets a vehicle out whatever its credentials: closes the open session, or only
-- logs the event if there is none. Raises MANUAL_OVERRIDE.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_guard_override_exit(
  IN p_request_id VARCHAR(64), IN p_lane_id SMALLINT UNSIGNED, IN p_plate_hmac BINARY(32),
  IN p_guard_user_id INT UNSIGNED, IN p_override_reason VARCHAR(255),
  OUT p_result VARCHAR(10), OUT p_reject_reason VARCHAR(40), OUT p_session_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  CALL sp_gate_exit_core(p_request_id, p_lane_id, p_plate_hmac, NULL, NULL,
                         p_guard_user_id, p_override_reason, p_result, p_reject_reason, p_session_id);
END//

-- ---------------------------------------------------------------------
-- Owner: access codes (decision §9.7)
-- ---------------------------------------------------------------------

-- The app makes a long random token, shows it as a QR code and passes only its HMAC.
-- ENTRY: vehicle not on campus. EXIT: vehicle has an open session.
-- Needs a permit valid now; for EXIT, also the permit used at entry still ACTIVE, because the
-- exit checks that one (test R31). A valid code the vehicle already has is revoked (FR8).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_create_access_code(
  IN  p_owner_user_id INT UNSIGNED,
  IN  p_vehicle_id    INT UNSIGNED,
  IN  p_code_type     VARCHAR(5),
  IN  p_code_hmac     BINARY(32),
  OUT p_code_id       INT UNSIGNED,
  OUT p_expires_at    DATETIME(3))
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_owner, v_user_person INT UNSIGNED DEFAULT NULL;
  DECLARE v_status VARCHAR(10);
  DECLARE v_open BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_s_permit INT UNSIGNED DEFAULT NULL;
  DECLARE v_s_entry DATETIME(3) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_code_id = NULL, p_expires_at = NULL;
  IF p_code_type IS NULL OR p_code_type NOT IN ('ENTRY', 'EXIT') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: type must be ENTRY or EXIT';
  END IF;
  IF p_code_hmac IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: code_hmac is required';
  END IF;
  IF NOT fn_user_has_role(p_owner_user_id, 'OWNER') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: caller is not an active OWNER account';
  END IF;
  IF NOT fn_is_app_actor(p_owner_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: caller does not match @app_user_id';
  END IF;
  SELECT person_id INTO v_user_person FROM app_users WHERE user_id = p_owner_user_id;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);

  SELECT owner_person_id, status INTO v_owner, v_status
  FROM vehicles WHERE vehicle_id = p_vehicle_id FOR UPDATE;
  IF v_status IS NULL OR v_status <> 'ACTIVE' OR NOT (v_owner <=> v_user_person) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: caller does not own this vehicle';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM permits WHERE vehicle_id = p_vehicle_id AND status = 'ACTIVE'
                   AND valid_from <= v_now AND (valid_until IS NULL OR valid_until > v_now)) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: vehicle has no valid permit';
  END IF;
  SELECT session_id, permit_id, entry_time INTO v_open, v_s_permit, v_s_entry FROM parking_sessions
  WHERE vehicle_id = p_vehicle_id AND open_flag = 1 FOR UPDATE;
  IF p_code_type = 'ENTRY' AND v_open IS NOT NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: vehicle is on campus, an ENTRY code is not possible';
  END IF;
  IF p_code_type = 'EXIT' AND v_open IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'access code: vehicle is not on campus, an EXIT code is not possible';
  END IF;
  IF p_code_type = 'EXIT' THEN
    IF NOT EXISTS (SELECT 1 FROM permits WHERE permit_id = v_s_permit AND status = 'ACTIVE') THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'access code: the permit used at entry is no longer ACTIVE, ask a guard to let the vehicle out';
    END IF;
    -- a request that started before the entry committed: the code must not be older than its session
    SET v_now = GREATEST(v_now, v_s_entry);
  END IF;

  UPDATE access_codes SET revoked_at = v_now WHERE vehicle_id = p_vehicle_id AND valid_flag = 1;
  INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at)
  VALUES (p_vehicle_id, p_code_type, p_code_hmac, v_now, v_now + INTERVAL 1 HOUR);
  SET p_code_id = LAST_INSERT_ID(), p_expires_at = v_now + INTERVAL 1 HOUR;
  COMMIT;
END//

-- The owner cancels a code. p_revoked = FALSE when the code was no longer valid
-- (already used, revoked or locked): nothing to do, not an error.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_revoke_access_code(
  IN  p_owner_user_id INT UNSIGNED,
  IN  p_code_id       INT UNSIGNED,
  OUT p_revoked       BOOLEAN)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_vehicle, v_owner, v_user_person INT UNSIGNED DEFAULT NULL;
  DECLARE v_valid TINYINT DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_revoked = FALSE;
  IF NOT fn_user_has_role(p_owner_user_id, 'OWNER') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'revoke code: caller is not an active OWNER account';
  END IF;
  IF NOT fn_is_app_actor(p_owner_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'revoke code: caller does not match @app_user_id';
  END IF;
  SELECT person_id INTO v_user_person FROM app_users WHERE user_id = p_owner_user_id;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);

  SELECT vehicle_id INTO v_vehicle FROM access_codes WHERE code_id = p_code_id;
  IF v_vehicle IS NOT NULL THEN
    SELECT owner_person_id INTO v_owner FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
  END IF;
  IF v_vehicle IS NULL OR NOT (v_owner <=> v_user_person) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'revoke code: caller does not own this code';
  END IF;
  SELECT valid_flag INTO v_valid FROM access_codes WHERE code_id = p_code_id FOR UPDATE;
  IF v_valid = 1 THEN
    UPDATE access_codes SET revoked_at = v_now WHERE code_id = p_code_id;
    SET p_revoked = TRUE;
  END IF;
  COMMIT;
END//

-- ---------------------------------------------------------------------
-- Guard: guest passes (decisions §9.3, §9.4, assumptions 5, 16)
-- ---------------------------------------------------------------------

-- Plate seen for the first time -> an ownerless vehicles row is created.
-- Refused for: a vehicle with an owner, a banned plate, a vehicle already on campus.
-- Unused ACTIVE passes of the vehicle are revoked, so the gate finds exactly one.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_issue_guest_pass(
  IN  p_guard_user_id     INT UNSIGNED,
  IN  p_plate_hmac        BINARY(32),
  IN  p_plate_enc         VARBINARY(255),
  IN  p_plate_masked      VARCHAR(20),
  IN  p_vehicle_type_id   TINYINT UNSIGNED,
  IN  p_person_type_id    TINYINT UNSIGNED,
  IN  p_visitor_name      VARCHAR(100),
  IN  p_visitor_phone_enc VARBINARY(255),
  IN  p_valid_until       DATETIME(3),
  OUT p_guest_pass_id     INT UNSIGNED,
  OUT p_vehicle_id        INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_vehicle, v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_vtype TINYINT UNSIGNED;
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE v_try TINYINT DEFAULT 0;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_guest_pass_id = NULL, p_vehicle_id = NULL;
  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: caller is not an active GUARD account';
  END IF;
  IF NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: caller does not match @app_user_id';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM person_types WHERE person_type_id = p_person_type_id
                   AND name IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: person type must be VISITOR or DELIVERY';
  END IF;
  IF p_plate_hmac IS NULL OR p_visitor_name IS NULL OR TRIM(p_visitor_name) = '' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: plate and visitor name are required';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);
  IF p_valid_until IS NULL OR p_valid_until <= v_now THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: valid_until must be in the future';
  END IF;
  IF p_valid_until > v_now + INTERVAL 7 DAY THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: valid for 7 days at most';
  END IF;

  -- A new plate has no row to lock, so two guards can both try to create it. The loser waits on
  -- uq_vehicles_active_plate, starts again and finds the winner's row (test C16).
  WHILE NOT v_done DO
    SET v_try = v_try + 1;
    IF v_try > 1 THEN
      SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
      START TRANSACTION;
    END IF;
    CALL sp_lock_vehicle_by_plate(p_plate_hmac, v_vehicle, v_owner, v_vtype);
    IF EXISTS (SELECT 1 FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id
               WHERE v.plate_hmac = p_plate_hmac AND b.valid_from <= v_now
                 AND (b.valid_until IS NULL OR b.valid_until > v_now)) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: plate is blacklisted';
    END IF;
    IF v_vehicle IS NOT NULL AND v_owner IS NOT NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: vehicle is registered to an owner';
    END IF;

    IF v_vehicle IS NULL THEN
      IF p_plate_enc IS NULL OR p_plate_masked IS NULL OR p_vehicle_type_id IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: new plate needs plate_enc, plate_masked and vehicle type';
      END IF;
      BEGIN
        DECLARE v_msg TEXT;
        DECLARE EXIT HANDLER FOR 1062
        BEGIN
          GET STACKED DIAGNOSTICS CONDITION 1 v_msg = MESSAGE_TEXT;
          IF v_try >= 3 OR v_msg NOT LIKE '%uq_vehicles_active_plate%' THEN RESIGNAL; END IF;
          ROLLBACK;                       -- also drops the lock left by the failed insert
          SET v_done = FALSE;
        END;
        SET v_done = TRUE;
        INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked)
        VALUES (p_vehicle_type_id, NULL, p_plate_hmac, p_plate_enc, p_plate_masked);
        SET v_vehicle = LAST_INSERT_ID();
      END;
    ELSEIF EXISTS (SELECT 1 FROM parking_sessions WHERE vehicle_id = v_vehicle AND open_flag = 1) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guest pass: vehicle is already on campus';
    ELSE
      SET v_done = TRUE;
      UPDATE guest_passes gp SET gp.status = 'REVOKED'
      WHERE gp.vehicle_id = v_vehicle AND gp.status = 'ACTIVE'
        AND NOT EXISTS (SELECT 1 FROM parking_sessions s WHERE s.guest_pass_id = gp.guest_pass_id);
    END IF;
  END WHILE;

  INSERT INTO guest_passes (vehicle_id, person_type_id, issued_by, visitor_name,
                            visitor_phone_enc, issued_at, valid_until)
  VALUES (v_vehicle, p_person_type_id, p_guard_user_id, p_visitor_name,
          p_visitor_phone_enc, v_now, p_valid_until);
  SET p_guest_pass_id = LAST_INSERT_ID(), p_vehicle_id = v_vehicle;
  COMMIT;
END//

-- Guard: cancel a pass that no visit has used, e.g. one issued for a mistyped plate. The vehicle
-- row is locked first, like at the gate: an entry at the same moment either finds the pass
-- cancelled, or uses it and the cancel is refused. A vehicle already inside can always leave.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_cancel_guest_pass(
  IN p_guard_user_id INT UNSIGNED,
  IN p_guest_pass_id INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_vehicle, v_locked INT UNSIGNED DEFAULT NULL;
  DECLARE v_status VARCHAR(10) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cancel pass: caller is not an active GUARD account';
  END IF;
  IF NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cancel pass: caller does not match @app_user_id';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT vehicle_id INTO v_vehicle FROM guest_passes WHERE guest_pass_id = p_guest_pass_id;
  IF v_vehicle IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cancel pass: pass not found';
  END IF;
  SELECT vehicle_id INTO v_locked FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
  SELECT status INTO v_status FROM guest_passes WHERE guest_pass_id = p_guest_pass_id FOR UPDATE;
  IF v_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cancel pass: already cancelled or replaced';
  END IF;
  IF EXISTS (SELECT 1 FROM parking_sessions WHERE guest_pass_id = p_guest_pass_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cancel pass: already used to enter';
  END IF;
  UPDATE guest_passes SET status = 'REVOKED' WHERE guest_pass_id = p_guest_pass_id;
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (p_guard_user_id, 'guest_passes', p_guest_pass_id, 'UPDATE',
          JSON_OBJECT('status', 'ACTIVE'), JSON_OBJECT('status', 'REVOKED'));
  COMMIT;
END//

-- ---------------------------------------------------------------------
-- Admin: permits, owners, sales (audited in audit_logs)
-- ---------------------------------------------------------------------

-- Issue or renew a permit. The vehicle row is locked first, so two admins issuing at
-- once are serialized (test R27); trigger trg_permits_no_overlap_ins is the backstop.
-- p_valid_from NULL = now. Renewal = p_valid_from at the old permit's valid_until.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_issue_permit(
  IN  p_admin_user_id INT UNSIGNED,
  IN  p_vehicle_id    INT UNSIGNED,
  IN  p_valid_from    DATETIME,
  IN  p_valid_until   DATETIME,
  OUT p_permit_id     INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_status VARCHAR(10);
  DECLARE v_from DATETIME;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_permit_id = NULL;
  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit: caller does not match @app_user_id';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_from = COALESCE(p_valid_from, NOW());

  SELECT owner_person_id, status INTO v_owner, v_status
  FROM vehicles WHERE vehicle_id = p_vehicle_id FOR UPDATE;
  IF v_status IS NULL OR v_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit: vehicle not found or RETIRED';
  END IF;
  IF v_owner IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit: vehicle has no owner';
  END IF;

  INSERT INTO permits (vehicle_id, valid_from, valid_until) VALUES (p_vehicle_id, v_from, p_valid_until);
  SET p_permit_id = LAST_INSERT_ID();
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, new_value)
  VALUES (p_admin_user_id, 'permits', p_permit_id, 'INSERT',
          JSON_OBJECT('vehicle_id', p_vehicle_id, 'valid_from', v_from,
                      'valid_until', p_valid_until, 'status', 'ACTIVE'));
  COMMIT;
END//

-- Register a guest (ownerless) vehicle to a person. Revokes its ACTIVE guest passes
-- in the same transaction (assumption 9). Refused while the vehicle is on campus or its plate
-- is banned (same rule as registration, transfer and guest passes).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_assign_owner(
  IN p_admin_user_id INT UNSIGNED,
  IN p_vehicle_id    INT UNSIGNED,
  IN p_person_id     INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_plate_hmac BINARY(32);
  DECLARE v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_status VARCHAR(10);
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: caller does not match @app_user_id';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM persons p JOIN person_types t ON t.person_type_id = p.person_type_id
                 WHERE p.person_id = p_person_id AND p.status = 'ACTIVE'
                   AND t.name NOT IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: person not found, INACTIVE or VISITOR/DELIVERY';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);

  SELECT owner_person_id, status, plate_hmac INTO v_owner, v_status, v_plate_hmac
  FROM vehicles WHERE vehicle_id = p_vehicle_id FOR UPDATE;
  IF v_status IS NULL OR v_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: vehicle not found or RETIRED';
  END IF;
  IF v_owner IS NOT NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: vehicle already has an owner; use sp_transfer_vehicle';
  END IF;
  IF EXISTS (SELECT 1 FROM parking_sessions WHERE vehicle_id = p_vehicle_id AND open_flag = 1) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: vehicle is on campus';
  END IF;
  IF EXISTS (SELECT 1 FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id
             WHERE v.plate_hmac = v_plate_hmac AND b.valid_from <= v_now
               AND (b.valid_until IS NULL OR b.valid_until > v_now)) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'assign owner: plate is blacklisted';
  END IF;

  UPDATE vehicles SET owner_person_id = p_person_id WHERE vehicle_id = p_vehicle_id;
  UPDATE guest_passes SET status = 'REVOKED' WHERE vehicle_id = p_vehicle_id AND status = 'ACTIVE';
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (p_admin_user_id, 'vehicles', p_vehicle_id, 'UPDATE',
          JSON_OBJECT('owner_person_id', NULL), JSON_OBJECT('owner_person_id', p_person_id));
  COMMIT;
END//

-- Vehicle sale, in ONE transaction: refuse if on campus or banned; revoke ACTIVE /
-- SUSPENDED permits and the valid code; retire the row; new row for the new owner.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_transfer_vehicle(
  IN  p_admin_user_id   INT UNSIGNED,
  IN  p_vehicle_id      INT UNSIGNED,
  IN  p_new_owner_id    INT UNSIGNED,
  OUT p_new_vehicle_id  INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_status VARCHAR(10);
  DECLARE v_vtype TINYINT UNSIGNED;
  DECLARE v_is_electric BOOLEAN DEFAULT FALSE;
  DECLARE v_campus_service VARCHAR(20) DEFAULT 'NONE';
  DECLARE v_battery_type VARCHAR(80) DEFAULT NULL;
  DECLARE v_charger_type VARCHAR(80) DEFAULT NULL;
  DECLARE v_plate_hmac BINARY(32);
  DECLARE v_plate_enc VARBINARY(255);
  DECLARE v_plate_masked VARCHAR(20);
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_new_vehicle_id = NULL;
  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: caller does not match @app_user_id';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM persons p JOIN person_types t ON t.person_type_id = p.person_type_id
                 WHERE p.person_id = p_new_owner_id AND p.status = 'ACTIVE'
                   AND t.name NOT IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: new owner not found, INACTIVE or VISITOR/DELIVERY';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);

  SELECT owner_person_id, status, vehicle_type_id, plate_hmac, plate_enc, plate_masked,
         is_electric, campus_service, battery_type, required_charger_type
    INTO v_owner, v_status, v_vtype, v_plate_hmac, v_plate_enc, v_plate_masked,
         v_is_electric, v_campus_service, v_battery_type, v_charger_type
  FROM vehicles WHERE vehicle_id = p_vehicle_id FOR UPDATE;
  IF v_status IS NULL OR v_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: vehicle not found or RETIRED';
  END IF;
  IF v_owner IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: vehicle has no owner; use sp_assign_owner';
  END IF;
  IF v_owner = p_new_owner_id THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: new owner is the current owner';
  END IF;
  IF EXISTS (SELECT 1 FROM parking_sessions WHERE vehicle_id = p_vehicle_id AND open_flag = 1) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: vehicle is on campus';
  END IF;
  IF EXISTS (SELECT 1 FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id
             WHERE v.plate_hmac = v_plate_hmac AND b.valid_from <= v_now
               AND (b.valid_until IS NULL OR b.valid_until > v_now)) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'transfer: plate is blacklisted';
  END IF;

  -- one audit row per permit revoked by the sale (the vehicle row lock keeps the set stable)
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  SELECT p_admin_user_id, 'permits', permit_id, 'UPDATE',
         JSON_OBJECT('status', status), JSON_OBJECT('status', 'REVOKED', 'cause', 'vehicle_transfer')
  FROM permits WHERE vehicle_id = p_vehicle_id AND status <> 'REVOKED';
  UPDATE permits SET status = 'REVOKED' WHERE vehicle_id = p_vehicle_id AND status <> 'REVOKED';
  UPDATE access_codes SET revoked_at = v_now WHERE vehicle_id = p_vehicle_id AND valid_flag = 1;
  UPDATE vehicles SET status = 'RETIRED' WHERE vehicle_id = p_vehicle_id;
  INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked,
                        is_electric, campus_service, battery_type, required_charger_type)
  VALUES (v_vtype, p_new_owner_id, v_plate_hmac, v_plate_enc, v_plate_masked,
          v_is_electric, v_campus_service, v_battery_type, v_charger_type);
  SET p_new_vehicle_id = LAST_INSERT_ID();

  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (p_admin_user_id, 'vehicles', p_vehicle_id, 'UPDATE',
          JSON_OBJECT('status', 'ACTIVE'), JSON_OBJECT('status', 'RETIRED', 'sold_to_vehicle_id', p_new_vehicle_id)),
         (p_admin_user_id, 'vehicles', p_new_vehicle_id, 'INSERT',
          NULL, JSON_OBJECT('owner_person_id', p_new_owner_id, 'from_vehicle_id', p_vehicle_id,
            'is_electric', v_is_electric, 'campus_service', v_campus_service,
            'battery_type_set', IF(v_battery_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON)),
            'charger_type_set', IF(v_charger_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON))));
  COMMIT;
END//

-- ---------------------------------------------------------------------
-- Admin: vehicles, permit status, bans (FR10); alerts (guard / admin)
-- Same conventions as above: role + @app_user_id check, one transaction, vehicle row
-- locked first. Procedures that change vehicles / permits write their own audit row
-- (those tables have no audit trigger); blacklist is audited by its trigger (triggers.sql).
-- ---------------------------------------------------------------------

-- Register a new vehicle that has an owner. A plate already ACTIVE is refused: an ownerless
-- (guest) row goes through sp_assign_owner, an owned row through sp_transfer_vehicle.
-- A banned plate cannot be registered (same rule as transfer and guest passes).
-- Two concurrent registrations of one plate: UNIQUE(active_plate) lets one through.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_register_vehicle(
  IN  p_admin_user_id   INT UNSIGNED,
  IN  p_owner_person_id INT UNSIGNED,
  IN  p_vehicle_type_id TINYINT UNSIGNED,
  IN  p_plate_hmac      BINARY(32),
  IN  p_plate_enc       VARBINARY(255),
  IN  p_plate_masked    VARCHAR(20),
  OUT p_vehicle_id      INT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3);
  DECLARE v_vehicle, v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_vtype TINYINT UNSIGNED;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_vehicle_id = NULL;
  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: caller does not match @app_user_id';
  END IF;
  IF p_plate_hmac IS NULL OR p_plate_enc IS NULL OR p_plate_masked IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: plate_hmac, plate_enc and plate_masked are required';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(3);

  -- First lock of the transaction, by PRIMARY KEY like every other writer: locking through
  -- the active_plate index deadlocked with sp_transfer_vehicle (test C14).
  CALL sp_lock_vehicle_by_plate(p_plate_hmac, v_vehicle, v_owner, v_vtype);

  IF NOT EXISTS (SELECT 1 FROM persons p JOIN person_types t ON t.person_type_id = p.person_type_id
                 WHERE p.person_id = p_owner_person_id AND p.status = 'ACTIVE'
                   AND t.name NOT IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: owner not found, INACTIVE or VISITOR/DELIVERY';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM vehicle_types WHERE vehicle_type_id = p_vehicle_type_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: unknown vehicle type';
  END IF;
  IF v_vehicle IS NOT NULL THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'register vehicle: plate already ACTIVE; use sp_assign_owner or sp_transfer_vehicle';
  END IF;
  IF EXISTS (SELECT 1 FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id
             WHERE v.plate_hmac = p_plate_hmac AND b.valid_from <= v_now
               AND (b.valid_until IS NULL OR b.valid_until > v_now)) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'register vehicle: plate is blacklisted';
  END IF;

  INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked)
  VALUES (p_vehicle_type_id, p_owner_person_id, p_plate_hmac, p_plate_enc, p_plate_masked);
  SET p_vehicle_id = LAST_INSERT_ID();
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, new_value)
  VALUES (p_admin_user_id, 'vehicles', p_vehicle_id, 'INSERT',
          JSON_OBJECT('owner_person_id', p_owner_person_id, 'vehicle_type_id', p_vehicle_type_id,
                      'plate_masked', p_plate_masked, 'status', 'ACTIVE'));
  COMMIT;
END//

-- Suspend, reactivate or revoke a permit. ACTIVE <-> SUSPENDED; ACTIVE / SUSPENDED -> REVOKED;
-- REVOKED is final (issue a new permit instead). Open sessions are not closed: like any
-- SUSPENDED / REVOKED credential, the permit is then refused on exit too, and a guard
-- override lets the vehicle out (ERD: what is checked on entry and on exit).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_set_permit_status(
  IN p_admin_user_id INT UNSIGNED,
  IN p_permit_id     INT UNSIGNED,
  IN p_status        VARCHAR(10))
SQL SECURITY DEFINER
BEGIN
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_old VARCHAR(10) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: caller does not match @app_user_id';
  END IF;
  IF p_status IS NULL OR p_status NOT IN ('ACTIVE', 'SUSPENDED', 'REVOKED') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: status must be ACTIVE, SUSPENDED or REVOKED';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;

  -- lock order: vehicle row, then the permit
  SELECT vehicle_id INTO v_vehicle FROM permits WHERE permit_id = p_permit_id;
  IF v_vehicle IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: permit not found';
  END IF;
  SELECT vehicle_id INTO v_vehicle FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
  SELECT status INTO v_old FROM permits WHERE permit_id = p_permit_id FOR UPDATE;

  IF v_old = 'REVOKED' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: a REVOKED permit is final; issue a new permit';
  END IF;
  IF v_old = p_status THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'permit status: permit already has this status';
  END IF;

  UPDATE permits SET status = p_status WHERE permit_id = p_permit_id;
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (p_admin_user_id, 'permits', p_permit_id, 'UPDATE',
          JSON_OBJECT('status', v_old), JSON_OBJECT('status', p_status));
  COMMIT;
END//

-- Lift a ban (blacklist rows are never edited directly by admins).
--   not started yet (valid_from >= now, including one created in the same second) -> DELETE;
--     ending it at "now" would break CHECK valid_until > valid_from
--   in force -> valid_until = now (the row stays: it explains past BLACKLISTED rejections)
--   already over -> refused
-- p_action returns 'DELETED' or 'ENDED'. Audit rows come from the blacklist triggers.
-- Blacklist times are DATETIME(0), so "now" is NOW() (whole seconds), not NOW(3).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_lift_blacklist(
  IN  p_admin_user_id INT UNSIGNED,
  IN  p_blacklist_id  INT UNSIGNED,
  OUT p_action        VARCHAR(10))
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME;
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_from, v_until DATETIME;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  SET p_action = NULL;
  IF NOT fn_user_has_role(p_admin_user_id, 'ADMIN') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'lift ban: caller is not an active ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_admin_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'lift ban: caller does not match @app_user_id';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW();

  SELECT vehicle_id INTO v_vehicle FROM blacklist WHERE blacklist_id = p_blacklist_id;
  IF v_vehicle IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'lift ban: ban not found';
  END IF;
  SELECT vehicle_id INTO v_vehicle FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
  SELECT valid_from, valid_until INTO v_from, v_until
  FROM blacklist WHERE blacklist_id = p_blacklist_id FOR UPDATE;

  IF v_until IS NOT NULL AND v_until <= v_now THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'lift ban: ban is already over';
  END IF;
  IF v_from >= v_now THEN
    DELETE FROM blacklist WHERE blacklist_id = p_blacklist_id;
    SET p_action = 'DELETED';
  ELSE
    UPDATE blacklist SET valid_until = v_now WHERE blacklist_id = p_blacklist_id;
    SET p_action = 'ENDED';
  END IF;
  COMMIT;
END//

-- Guard or admin marks an alert as handled. Only once: a resolved alert keeps its resolver.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_resolve_alert(
  IN p_user_id  INT UNSIGNED,
  IN p_alert_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_found BIGINT UNSIGNED DEFAULT NULL;
  DECLARE v_resolved DATETIME(3) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  IF NOT (fn_user_has_role(p_user_id, 'GUARD') OR fn_user_has_role(p_user_id, 'ADMIN')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resolve alert: caller is not an active GUARD or ADMIN account';
  END IF;
  IF NOT fn_is_app_actor(p_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resolve alert: caller does not match @app_user_id';
  END IF;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT alert_id, resolved_at INTO v_found, v_resolved
  FROM alerts WHERE alert_id = p_alert_id FOR UPDATE;
  IF v_found IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resolve alert: alert not found';
  END IF;
  IF v_resolved IS NOT NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'resolve alert: already resolved';
  END IF;
  UPDATE alerts SET resolved_at = NOW(3), resolved_by = p_user_id WHERE alert_id = p_alert_id;
  COMMIT;
END//

DELIMITER ;
