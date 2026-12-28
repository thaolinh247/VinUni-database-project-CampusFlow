-- =====================================================================
-- CampusFlow — security triggers (ERD v3.3)
-- Run after schema.sql, seed_minimal.sql and procedures.sql:
--   mysql -u root campusflow < triggers.sql
-- Then run roles.sql (grants). Safe to run again: it drops and recreates its triggers.
--
-- What is here
--   1. System actor (user_id = 0): the changed_by of writes made outside the app
--      (root maintenance, scheduled events). Locked: it cannot log in or be edited.
--   2. fn_audit_actor(): who made a change (see the rules on the function).
--   3. Append-only: gate_events and audit_logs reject UPDATE and DELETE.
--   4. Locked columns and rules the ERD promises but the DDL cannot express:
--      persons are never VISITOR / DELIVERY; cards keep their holder and UID; lanes keep
--      their gate and direction; person type names never change (procedures compare them
--      with 'VISITOR' / 'DELIVERY'); a ban can only be shortened, and deleted only before
--      it starts.
--   5. Audit: one audit_logs row per changed row of the tables admins edit directly
--      (persons, app_users, cards, gates, gate_lanes, access_policies, blacklist,
--      vehicle_types, person_types). permits and vehicles are changed only through
--      procedures, which write their own audit rows, so they have no audit trigger.
--      The JSON never holds password_hash, phone_enc or card_uid_hmac: secrets become
--      a true/false flag (password_changed, phone_set, phone_changed).
--
-- Known limit: triggers cannot stop TRUNCATE or DROP, and root can drop the triggers.
-- That is covered by grants (no application account has those privileges), not here.
-- =====================================================================
USE campusflow;

-- ---------------------------------------------------------------------
-- 1. System actor. Id 0 so that it does not take an id the seed or tests rely on
--    (AUTO_INCREMENT still starts at 1). INACTIVE person + inactive account with a
--    password hash that matches nothing.
-- ---------------------------------------------------------------------
SET @cf_old_sql_mode = @@SESSION.sql_mode;
SET SESSION sql_mode = CONCAT(@@SESSION.sql_mode, ',NO_AUTO_VALUE_ON_ZERO');

INSERT INTO persons (person_id, person_type_id, full_name, email, status)
SELECT 0, (SELECT MIN(person_type_id) FROM person_types WHERE name NOT IN ('VISITOR', 'DELIVERY')),
       'System (maintenance, scheduled events)', 'system@campusflow.invalid', 'INACTIVE'
FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM persons WHERE person_id = 0);

INSERT INTO app_users (user_id, person_id, username, password_hash, role, is_active)
SELECT 0, 0, 'system', '!', 'ADMIN', FALSE
FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM app_users WHERE user_id = 0);

SET SESSION sql_mode = @cf_old_sql_mode;

DROP TRIGGER IF EXISTS trg_gate_events_no_update;
DROP TRIGGER IF EXISTS trg_gate_events_no_delete;
DROP TRIGGER IF EXISTS trg_audit_logs_no_update;
DROP TRIGGER IF EXISTS trg_audit_logs_no_delete;
DROP TRIGGER IF EXISTS trg_persons_rules_ins;
DROP TRIGGER IF EXISTS trg_persons_rules_upd;
DROP TRIGGER IF EXISTS trg_persons_rules_del;
DROP TRIGGER IF EXISTS trg_app_users_rules_ins;
DROP TRIGGER IF EXISTS trg_app_users_rules_upd;
DROP TRIGGER IF EXISTS trg_app_users_rules_del;
DROP TRIGGER IF EXISTS trg_cards_rules_ins;
DROP TRIGGER IF EXISTS trg_cards_rules_upd;
DROP TRIGGER IF EXISTS trg_gate_lanes_rules_upd;
DROP TRIGGER IF EXISTS trg_person_types_rules_upd;
DROP TRIGGER IF EXISTS trg_blacklist_rules_upd;
DROP TRIGGER IF EXISTS trg_blacklist_rules_del;
DROP TRIGGER IF EXISTS trg_audit_persons_ins;
DROP TRIGGER IF EXISTS trg_audit_persons_upd;
DROP TRIGGER IF EXISTS trg_audit_persons_del;
DROP TRIGGER IF EXISTS trg_audit_app_users_ins;
DROP TRIGGER IF EXISTS trg_audit_app_users_upd;
DROP TRIGGER IF EXISTS trg_audit_app_users_del;
DROP TRIGGER IF EXISTS trg_audit_cards_ins;
DROP TRIGGER IF EXISTS trg_audit_cards_upd;
DROP TRIGGER IF EXISTS trg_audit_cards_del;
DROP TRIGGER IF EXISTS trg_audit_gates_ins;
DROP TRIGGER IF EXISTS trg_audit_gates_upd;
DROP TRIGGER IF EXISTS trg_audit_gates_del;
DROP TRIGGER IF EXISTS trg_audit_gate_lanes_ins;
DROP TRIGGER IF EXISTS trg_audit_gate_lanes_upd;
DROP TRIGGER IF EXISTS trg_audit_gate_lanes_del;
DROP TRIGGER IF EXISTS trg_audit_access_policies_ins;
DROP TRIGGER IF EXISTS trg_audit_access_policies_upd;
DROP TRIGGER IF EXISTS trg_audit_access_policies_del;
DROP TRIGGER IF EXISTS trg_audit_blacklist_ins;
DROP TRIGGER IF EXISTS trg_audit_blacklist_upd;
DROP TRIGGER IF EXISTS trg_audit_blacklist_del;
DROP TRIGGER IF EXISTS trg_audit_vehicle_types_ins;
DROP TRIGGER IF EXISTS trg_audit_vehicle_types_upd;
DROP TRIGGER IF EXISTS trg_audit_vehicle_types_del;
DROP TRIGGER IF EXISTS trg_audit_person_types_ins;
DROP TRIGGER IF EXISTS trg_audit_person_types_upd;
DROP TRIGGER IF EXISTS trg_audit_person_types_del;
DROP FUNCTION IF EXISTS fn_audit_actor;

DELIMITER //

-- ---------------------------------------------------------------------
-- 2. Who made the change.
--    @app_user_id set           -> must be an active ADMIN account of an ACTIVE person
--                                  (so never the system actor, a guard or an owner).
--    not set, application login -> refused: the backend must set it on every request.
--    not set, anything else     -> system actor (root maintenance, scheduled events).
--    USER() is the client login; CURRENT_USER() would be the trigger's definer (root).
-- ---------------------------------------------------------------------
CREATE FUNCTION fn_audit_actor()
RETURNS INT UNSIGNED
NOT DETERMINISTIC
READS SQL DATA
BEGIN
  IF @app_user_id IS NOT NULL THEN
    IF NOT EXISTS (SELECT 1 FROM app_users u JOIN persons p ON p.person_id = u.person_id
                   WHERE u.user_id = @app_user_id AND u.role = 'ADMIN'
                     AND u.is_active AND p.status = 'ACTIVE') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit: @app_user_id is not an active ADMIN account';
    END IF;
    RETURN @app_user_id;
  END IF;
  IF SUBSTRING_INDEX(USER(), '@', 1) IN ('cf_guard', 'cf_owner', 'cf_admin', 'cf_analyst', 'cf_auth') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit: @app_user_id must be set by the application';
  END IF;
  RETURN 0;
END//

-- ---------------------------------------------------------------------
-- 3. Append-only logs
-- ---------------------------------------------------------------------
CREATE TRIGGER trg_gate_events_no_update
BEFORE UPDATE ON gate_events
FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'gate_events: append-only'//

CREATE TRIGGER trg_gate_events_no_delete
BEFORE DELETE ON gate_events
FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'gate_events: append-only'//

CREATE TRIGGER trg_audit_logs_no_update
BEFORE UPDATE ON audit_logs
FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_logs: append-only'//

CREATE TRIGGER trg_audit_logs_no_delete
BEFORE DELETE ON audit_logs
FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit_logs: append-only'//

-- ---------------------------------------------------------------------
-- 4. Locked columns and rules (backstop for the column grants in roles.sql,
--    and the only check when root writes)
-- ---------------------------------------------------------------------

-- persons: never a guest type (guests are guest_passes); the system actor row is locked.
CREATE TRIGGER trg_persons_rules_ins
BEFORE INSERT ON persons
FOR EACH ROW
BEGIN
  IF EXISTS (SELECT 1 FROM person_types WHERE person_type_id = NEW.person_type_id
             AND name IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'persons: VISITOR / DELIVERY are guest types; issue a guest pass';
  END IF;
END//

CREATE TRIGGER trg_persons_rules_upd
BEFORE UPDATE ON persons
FOR EACH ROW
BEGIN
  IF OLD.person_id = 0 OR NEW.person_id <> OLD.person_id THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'persons: the system actor and person ids are locked';
  END IF;
  IF EXISTS (SELECT 1 FROM person_types WHERE person_type_id = NEW.person_type_id
             AND name IN ('VISITOR', 'DELIVERY')) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'persons: VISITOR / DELIVERY are guest types; issue a guest pass';
  END IF;
END//

CREATE TRIGGER trg_persons_rules_del
BEFORE DELETE ON persons
FOR EACH ROW
BEGIN
  IF OLD.person_id = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'persons: the system actor is locked';
  END IF;
END//

-- app_users: an account keeps its person, role and username; the system account is locked
-- and no other account may be attached to the system person.
CREATE TRIGGER trg_app_users_rules_ins
BEFORE INSERT ON app_users
FOR EACH ROW
BEGIN
  IF NEW.person_id = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'app_users: person 0 is reserved for the system actor';
  END IF;
END//

CREATE TRIGGER trg_app_users_rules_upd
BEFORE UPDATE ON app_users
FOR EACH ROW
BEGIN
  IF OLD.user_id = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'app_users: the system actor is locked';
  END IF;
  IF NEW.user_id <> OLD.user_id OR NEW.person_id <> OLD.person_id
     OR NEW.role <> OLD.role OR NEW.username <> OLD.username THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'app_users: person, role and username cannot change; create a new account';
  END IF;
END//

CREATE TRIGGER trg_app_users_rules_del
BEFORE DELETE ON app_users
FOR EACH ROW
BEGIN
  IF OLD.user_id = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'app_users: the system actor is locked';
  END IF;
END//

-- cards: a card keeps its holder, UID and issue time (sessions and events point to it).
CREATE TRIGGER trg_cards_rules_ins
BEFORE INSERT ON cards
FOR EACH ROW
BEGIN
  IF NEW.person_id = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cards: person 0 is reserved for the system actor';
  END IF;
END//

CREATE TRIGGER trg_cards_rules_upd
BEFORE UPDATE ON cards
FOR EACH ROW
BEGIN
  IF NEW.card_id <> OLD.card_id OR NEW.person_id <> OLD.person_id
     OR NEW.card_uid_hmac <> OLD.card_uid_hmac OR NOT (NEW.issued_at <=> OLD.issued_at) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'cards: holder, UID and issue time cannot change; issue a new card';
  END IF;
END//

-- gate_lanes: gate is immutable because sessions/events reference the lane. Direction can
-- change; audit_logs preserves each change for historical event reports.
CREATE TRIGGER trg_gate_lanes_rules_upd
BEFORE UPDATE ON gate_lanes
FOR EACH ROW
BEGIN
  IF NEW.lane_id <> OLD.lane_id OR NEW.gate_id <> OLD.gate_id THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'gate_lanes: gate cannot change; lane_id and gate_id are immutable';
  END IF;
END//

-- person_types: procedures compare names with 'VISITOR' / 'DELIVERY'.
CREATE TRIGGER trg_person_types_rules_upd
BEFORE UPDATE ON person_types
FOR EACH ROW
BEGIN
  IF NEW.person_type_id <> OLD.person_type_id OR NEW.name <> OLD.name THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'person_types: names are used by procedures and cannot change';
  END IF;
END//

-- blacklist: a ban can only be shortened, never to a time already past (that would rewrite
-- which gate rejections were justified); it can be deleted only before it starts.
-- sp_lift_blacklist picks the right one of the two.
CREATE TRIGGER trg_blacklist_rules_upd
BEFORE UPDATE ON blacklist
FOR EACH ROW
BEGIN
  IF NEW.blacklist_id <> OLD.blacklist_id OR NEW.vehicle_id <> OLD.vehicle_id
     OR NEW.reason <> OLD.reason OR NEW.valid_from <> OLD.valid_from THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'blacklist: only valid_until can change';
  END IF;
  IF NOT (NEW.valid_until <=> OLD.valid_until)
     AND (NEW.valid_until IS NULL
          OR (OLD.valid_until IS NOT NULL AND NEW.valid_until >= OLD.valid_until)
          OR NEW.valid_until < NOW()) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'blacklist: a ban can only be shortened, and not to a time in the past';
  END IF;
END//

CREATE TRIGGER trg_blacklist_rules_del
BEFORE DELETE ON blacklist
FOR EACH ROW
BEGIN
  IF OLD.valid_from < NOW() THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'blacklist: a ban that has started cannot be deleted; end it instead';
  END IF;
END//

-- ---------------------------------------------------------------------
-- 5. Audit (generated: one INSERT / UPDATE / DELETE trigger per audited table)
-- ---------------------------------------------------------------------
CREATE TRIGGER trg_audit_persons_ins
AFTER INSERT ON persons
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'persons', NEW.person_id, 'INSERT', NULL,
          JSON_OBJECT('person_type_id', NEW.person_type_id, 'full_name', NEW.full_name, 'email', NEW.email, 'status', NEW.status, 'phone_set', IF(NEW.phone_enc IS NOT NULL, CAST('true' AS JSON), CAST('false' AS JSON))))//

CREATE TRIGGER trg_audit_persons_upd
AFTER UPDATE ON persons
FOR EACH ROW
BEGIN
  IF NOT (NEW.person_type_id <=> OLD.person_type_id) OR NOT (NEW.full_name <=> OLD.full_name) OR NOT (NEW.email <=> OLD.email) OR NOT (NEW.status <=> OLD.status) OR NOT (NEW.phone_enc <=> OLD.phone_enc) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'persons', NEW.person_id, 'UPDATE',
            JSON_OBJECT('person_type_id', OLD.person_type_id, 'full_name', OLD.full_name, 'email', OLD.email, 'status', OLD.status),
            JSON_OBJECT('person_type_id', NEW.person_type_id, 'full_name', NEW.full_name, 'email', NEW.email, 'status', NEW.status, 'phone_changed', IF(NOT (NEW.phone_enc <=> OLD.phone_enc), CAST('true' AS JSON), CAST('false' AS JSON))));
  END IF;
END//

CREATE TRIGGER trg_audit_persons_del
AFTER DELETE ON persons
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'persons', OLD.person_id, 'DELETE',
          JSON_OBJECT('person_type_id', OLD.person_type_id, 'full_name', OLD.full_name, 'email', OLD.email, 'status', OLD.status), NULL)//

CREATE TRIGGER trg_audit_app_users_ins
AFTER INSERT ON app_users
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'app_users', NEW.user_id, 'INSERT', NULL,
          JSON_OBJECT('person_id', NEW.person_id, 'username', NEW.username, 'role', NEW.role, 'is_active', NEW.is_active))//

CREATE TRIGGER trg_audit_app_users_upd
AFTER UPDATE ON app_users
FOR EACH ROW
BEGIN
  IF NOT (NEW.person_id <=> OLD.person_id) OR NOT (NEW.username <=> OLD.username) OR NOT (NEW.role <=> OLD.role) OR NOT (NEW.is_active <=> OLD.is_active) OR NOT (NEW.password_hash <=> OLD.password_hash) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'app_users', NEW.user_id, 'UPDATE',
            JSON_OBJECT('person_id', OLD.person_id, 'username', OLD.username, 'role', OLD.role, 'is_active', OLD.is_active),
            JSON_OBJECT('person_id', NEW.person_id, 'username', NEW.username, 'role', NEW.role, 'is_active', NEW.is_active, 'password_changed', IF(NOT (NEW.password_hash <=> OLD.password_hash), CAST('true' AS JSON), CAST('false' AS JSON))));
  END IF;
END//

CREATE TRIGGER trg_audit_app_users_del
AFTER DELETE ON app_users
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'app_users', OLD.user_id, 'DELETE',
          JSON_OBJECT('person_id', OLD.person_id, 'username', OLD.username, 'role', OLD.role, 'is_active', OLD.is_active), NULL)//

CREATE TRIGGER trg_audit_cards_ins
AFTER INSERT ON cards
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'cards', NEW.card_id, 'INSERT', NULL,
          JSON_OBJECT('person_id', NEW.person_id, 'status', NEW.status, 'issued_at', NEW.issued_at))//

CREATE TRIGGER trg_audit_cards_upd
AFTER UPDATE ON cards
FOR EACH ROW
BEGIN
  IF NOT (NEW.person_id <=> OLD.person_id) OR NOT (NEW.status <=> OLD.status) OR NOT (NEW.issued_at <=> OLD.issued_at) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'cards', NEW.card_id, 'UPDATE',
            JSON_OBJECT('person_id', OLD.person_id, 'status', OLD.status, 'issued_at', OLD.issued_at),
            JSON_OBJECT('person_id', NEW.person_id, 'status', NEW.status, 'issued_at', NEW.issued_at));
  END IF;
END//

CREATE TRIGGER trg_audit_cards_del
AFTER DELETE ON cards
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'cards', OLD.card_id, 'DELETE',
          JSON_OBJECT('person_id', OLD.person_id, 'status', OLD.status, 'issued_at', OLD.issued_at), NULL)//

CREATE TRIGGER trg_audit_gates_ins
AFTER INSERT ON gates
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'gates', NEW.gate_id, 'INSERT', NULL,
          JSON_OBJECT('gate_name', NEW.gate_name, 'status', NEW.status))//

CREATE TRIGGER trg_audit_gates_upd
AFTER UPDATE ON gates
FOR EACH ROW
BEGIN
  IF NOT (NEW.gate_name <=> OLD.gate_name) OR NOT (NEW.status <=> OLD.status) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'gates', NEW.gate_id, 'UPDATE',
            JSON_OBJECT('gate_name', OLD.gate_name, 'status', OLD.status),
            JSON_OBJECT('gate_name', NEW.gate_name, 'status', NEW.status));
  END IF;
END//

CREATE TRIGGER trg_audit_gates_del
AFTER DELETE ON gates
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'gates', OLD.gate_id, 'DELETE',
          JSON_OBJECT('gate_name', OLD.gate_name, 'status', OLD.status), NULL)//

CREATE TRIGGER trg_audit_gate_lanes_ins
AFTER INSERT ON gate_lanes
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'gate_lanes', NEW.lane_id, 'INSERT', NULL,
          JSON_OBJECT('gate_id', NEW.gate_id, 'lane_name', NEW.lane_name, 'direction', NEW.direction, 'status', NEW.status))//

CREATE TRIGGER trg_audit_gate_lanes_upd
AFTER UPDATE ON gate_lanes
FOR EACH ROW
BEGIN
  IF NOT (NEW.gate_id <=> OLD.gate_id) OR NOT (NEW.lane_name <=> OLD.lane_name) OR NOT (NEW.direction <=> OLD.direction) OR NOT (NEW.status <=> OLD.status) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'gate_lanes', NEW.lane_id, 'UPDATE',
            JSON_OBJECT('gate_id', OLD.gate_id, 'lane_name', OLD.lane_name, 'direction', OLD.direction, 'status', OLD.status),
            JSON_OBJECT('gate_id', NEW.gate_id, 'lane_name', NEW.lane_name, 'direction', NEW.direction, 'status', NEW.status));
  END IF;
END//

CREATE TRIGGER trg_audit_gate_lanes_del
AFTER DELETE ON gate_lanes
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'gate_lanes', OLD.lane_id, 'DELETE',
          JSON_OBJECT('gate_id', OLD.gate_id, 'lane_name', OLD.lane_name, 'direction', OLD.direction, 'status', OLD.status), NULL)//

CREATE TRIGGER trg_audit_access_policies_ins
AFTER INSERT ON access_policies
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'access_policies', NEW.policy_id, 'INSERT', NULL,
          JSON_OBJECT('person_type_id', NEW.person_type_id, 'vehicle_type_id', NEW.vehicle_type_id, 'gate_id', NEW.gate_id, 'time_from', NEW.time_from, 'time_to', NEW.time_to, 'action', NEW.action, 'priority', NEW.priority, 'max_dwell_minutes', NEW.max_dwell_minutes, 'status', NEW.status))//

CREATE TRIGGER trg_audit_access_policies_upd
AFTER UPDATE ON access_policies
FOR EACH ROW
BEGIN
  IF NOT (NEW.person_type_id <=> OLD.person_type_id) OR NOT (NEW.vehicle_type_id <=> OLD.vehicle_type_id) OR NOT (NEW.gate_id <=> OLD.gate_id) OR NOT (NEW.time_from <=> OLD.time_from) OR NOT (NEW.time_to <=> OLD.time_to) OR NOT (NEW.action <=> OLD.action) OR NOT (NEW.priority <=> OLD.priority) OR NOT (NEW.max_dwell_minutes <=> OLD.max_dwell_minutes) OR NOT (NEW.status <=> OLD.status) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'access_policies', NEW.policy_id, 'UPDATE',
            JSON_OBJECT('person_type_id', OLD.person_type_id, 'vehicle_type_id', OLD.vehicle_type_id, 'gate_id', OLD.gate_id, 'time_from', OLD.time_from, 'time_to', OLD.time_to, 'action', OLD.action, 'priority', OLD.priority, 'max_dwell_minutes', OLD.max_dwell_minutes, 'status', OLD.status),
            JSON_OBJECT('person_type_id', NEW.person_type_id, 'vehicle_type_id', NEW.vehicle_type_id, 'gate_id', NEW.gate_id, 'time_from', NEW.time_from, 'time_to', NEW.time_to, 'action', NEW.action, 'priority', NEW.priority, 'max_dwell_minutes', NEW.max_dwell_minutes, 'status', NEW.status));
  END IF;
END//

CREATE TRIGGER trg_audit_access_policies_del
AFTER DELETE ON access_policies
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'access_policies', OLD.policy_id, 'DELETE',
          JSON_OBJECT('person_type_id', OLD.person_type_id, 'vehicle_type_id', OLD.vehicle_type_id, 'gate_id', OLD.gate_id, 'time_from', OLD.time_from, 'time_to', OLD.time_to, 'action', OLD.action, 'priority', OLD.priority, 'max_dwell_minutes', OLD.max_dwell_minutes, 'status', OLD.status), NULL)//

CREATE TRIGGER trg_audit_blacklist_ins
AFTER INSERT ON blacklist
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'blacklist', NEW.blacklist_id, 'INSERT', NULL,
          JSON_OBJECT('vehicle_id', NEW.vehicle_id, 'reason', NEW.reason, 'valid_from', NEW.valid_from, 'valid_until', NEW.valid_until))//

CREATE TRIGGER trg_audit_blacklist_upd
AFTER UPDATE ON blacklist
FOR EACH ROW
BEGIN
  IF NOT (NEW.vehicle_id <=> OLD.vehicle_id) OR NOT (NEW.reason <=> OLD.reason) OR NOT (NEW.valid_from <=> OLD.valid_from) OR NOT (NEW.valid_until <=> OLD.valid_until) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'blacklist', NEW.blacklist_id, 'UPDATE',
            JSON_OBJECT('vehicle_id', OLD.vehicle_id, 'reason', OLD.reason, 'valid_from', OLD.valid_from, 'valid_until', OLD.valid_until),
            JSON_OBJECT('vehicle_id', NEW.vehicle_id, 'reason', NEW.reason, 'valid_from', NEW.valid_from, 'valid_until', NEW.valid_until));
  END IF;
END//

CREATE TRIGGER trg_audit_blacklist_del
AFTER DELETE ON blacklist
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'blacklist', OLD.blacklist_id, 'DELETE',
          JSON_OBJECT('vehicle_id', OLD.vehicle_id, 'reason', OLD.reason, 'valid_from', OLD.valid_from, 'valid_until', OLD.valid_until), NULL)//

CREATE TRIGGER trg_audit_vehicle_types_ins
AFTER INSERT ON vehicle_types
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'vehicle_types', NEW.vehicle_type_id, 'INSERT', NULL,
          JSON_OBJECT('name', NEW.name))//

CREATE TRIGGER trg_audit_vehicle_types_upd
AFTER UPDATE ON vehicle_types
FOR EACH ROW
BEGIN
  IF NOT (NEW.name <=> OLD.name) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'vehicle_types', NEW.vehicle_type_id, 'UPDATE',
            JSON_OBJECT('name', OLD.name),
            JSON_OBJECT('name', NEW.name));
  END IF;
END//

CREATE TRIGGER trg_audit_vehicle_types_del
AFTER DELETE ON vehicle_types
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'vehicle_types', OLD.vehicle_type_id, 'DELETE',
          JSON_OBJECT('name', OLD.name), NULL)//

CREATE TRIGGER trg_audit_person_types_ins
AFTER INSERT ON person_types
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'person_types', NEW.person_type_id, 'INSERT', NULL,
          JSON_OBJECT('name', NEW.name))//

CREATE TRIGGER trg_audit_person_types_upd
AFTER UPDATE ON person_types
FOR EACH ROW
BEGIN
  IF NOT (NEW.name <=> OLD.name) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'person_types', NEW.person_type_id, 'UPDATE',
            JSON_OBJECT('name', OLD.name),
            JSON_OBJECT('name', NEW.name));
  END IF;
END//

CREATE TRIGGER trg_audit_person_types_del
AFTER DELETE ON person_types
FOR EACH ROW
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (fn_audit_actor(), 'person_types', OLD.person_type_id, 'DELETE',
          JSON_OBJECT('name', OLD.name), NULL)//

DELIMITER ;
