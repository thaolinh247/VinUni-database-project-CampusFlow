-- CampusFlow parking-policy Phase B: procedures, triggers, views and additive cf_definer grants.
-- Requires Phase A tables/columns and base helpers from triggers.sql/procedures.sql.
USE campusflow;

-- SQL SECURITY DEFINER grants for the three guard workflows and the scheduler.
GRANT SELECT, INSERT, UPDATE ON campusflow.parking_registrations TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT ON campusflow.parking_area_assignments TO 'cf_definer'@'localhost';
GRANT SELECT, INSERT, UPDATE ON campusflow.parking_violations TO 'cf_definer'@'localhost';
GRANT SELECT ON campusflow.parking_areas TO 'cf_definer'@'localhost';
GRANT UPDATE (is_electric, campus_service, battery_type, required_charger_type) ON campusflow.vehicles TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.parking_sessions TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.parking_registrations TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.parking_area_assignments TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.parking_violations TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.vehicles TO 'cf_definer'@'localhost';
GRANT TRIGGER ON campusflow.persons TO 'cf_definer'@'localhost';

DELIMITER //

-- Guard submissions are accepted only when filed at least one weekday before the 24-hour
-- threshold. Public holidays are not defined in the notice and therefore are not excluded.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_register_long_stay(
  IN p_guard_user_id INT UNSIGNED,
  IN p_plate_hmac BINARY(32),
  IN p_expected_entry_at DATETIME(3),
  IN p_expected_exit_at DATETIME(3),
  OUT p_registration_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3) DEFAULT NOW(3);
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_notice_deadline DATETIME(3);
  DECLARE v_candidate BIGINT UNSIGNED DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  SET p_registration_id = NULL;
  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') OR NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'long-stay registration: active guard required';
  END IF;
  IF p_expected_entry_at IS NULL OR p_expected_exit_at IS NULL
     OR p_expected_exit_at <= p_expected_entry_at + INTERVAL 1 DAY THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'long-stay registration: expected exit must be more than 24 hours after entry';
  END IF;
  SET v_notice_deadline = p_expected_entry_at + INTERVAL 1 DAY;
  SET v_notice_deadline = v_notice_deadline - INTERVAL 1 DAY;
  WHILE DAYOFWEEK(v_notice_deadline) IN (1, 7) DO
    SET v_notice_deadline = v_notice_deadline - INTERVAL 1 DAY;
  END WHILE;
  IF v_now > v_notice_deadline THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'long-stay registration must be filed at least one working day before the 24-hour limit';
  END IF;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT vehicle_id INTO v_vehicle FROM vehicles
    WHERE plate_hmac = p_plate_hmac AND status = 'ACTIVE' FOR UPDATE;
  IF v_vehicle IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'long-stay registration: vehicle must be registered at the gate first';
  END IF;
  SELECT registration_id INTO v_candidate FROM parking_registrations
    WHERE vehicle_id = v_vehicle AND session_id IS NULL FOR UPDATE;
  IF v_candidate IS NOT NULL THEN
    -- Not used by a visit yet (no-show, or wrong dates): filing again replaces its dates.
    -- The old dates stay in audit_logs. Without this the vehicle could never register again.
    UPDATE parking_registrations
       SET expected_entry_at = p_expected_entry_at, expected_exit_at = p_expected_exit_at,
           notice_deadline_at = v_notice_deadline, registered_at = v_now, registered_by = p_guard_user_id
     WHERE registration_id = v_candidate;
    SET p_registration_id = v_candidate;
  ELSE
    INSERT INTO parking_registrations
      (vehicle_id, expected_entry_at, expected_exit_at, notice_deadline_at, registered_by)
    VALUES (v_vehicle, p_expected_entry_at, p_expected_exit_at, v_notice_deadline, p_guard_user_id);
    SET p_registration_id = LAST_INSERT_ID();
  END IF;
  COMMIT;
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_set_vehicle_policy(
  IN p_user_id INT UNSIGNED,
  IN p_vehicle_id INT UNSIGNED,
  IN p_is_electric BOOLEAN,
  IN p_campus_service VARCHAR(20),
  IN p_battery_type VARCHAR(80),
  IN p_required_charger_type VARCHAR(80))
SQL SECURITY DEFINER
BEGIN
  DECLARE v_role VARCHAR(10);
  DECLARE v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_vehicle_type VARCHAR(30) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  IF NOT fn_is_app_actor(p_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle policy: caller does not match the active account';
  END IF;
  SET v_role = IF(fn_user_has_role(p_user_id, 'ADMIN'), 'ADMIN',
                  IF(fn_user_has_role(p_user_id, 'GUARD'), 'GUARD', NULL));
  IF v_role IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle policy: admin or guard required'; END IF;
  IF p_campus_service NOT IN ('NONE','TAXI','MOTORBIKE_TAXI','RIDE_HAILING')
     OR ((p_battery_type IS NOT NULL OR p_required_charger_type IS NOT NULL) AND NOT p_is_electric) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'choose a valid service and battery type';
  END IF;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT v.vehicle_id, v.owner_person_id, vt.name INTO v_vehicle, v_owner, v_vehicle_type
  FROM vehicles v JOIN vehicle_types vt ON vt.vehicle_type_id=v.vehicle_type_id
    WHERE v.vehicle_id = p_vehicle_id AND v.status = 'ACTIVE' FOR UPDATE OF v;
  IF v_vehicle IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle not found'; END IF;
  IF v_role = 'GUARD' AND v_owner IS NOT NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'guards may classify guest vehicles only';
  END IF;
  IF (p_campus_service = 'TAXI' AND v_vehicle_type <> 'CAR')
     OR (p_campus_service = 'MOTORBIKE_TAXI' AND v_vehicle_type <> 'MOTORCYCLE') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'campus service does not match the registered vehicle type';
  END IF;
  UPDATE vehicles SET is_electric = p_is_electric,
    campus_service = p_campus_service,
    battery_type = NULLIF(TRIM(p_battery_type), ''),
    required_charger_type = NULLIF(TRIM(p_required_charger_type), '')
  WHERE vehicle_id = p_vehicle_id;
  COMMIT;
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_set_parking_area(
  IN p_guard_user_id INT UNSIGNED,
  IN p_session_id BIGINT UNSIGNED,
  IN p_area_id SMALLINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_owner INT UNSIGNED DEFAULT NULL;
  DECLARE v_area_type VARCHAR(20) DEFAULT NULL;
  DECLARE v_vehicle_type VARCHAR(30) DEFAULT NULL;
  DECLARE v_electric BOOLEAN DEFAULT FALSE;
  DECLARE v_resident BOOLEAN DEFAULT FALSE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') OR NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking area: active guard required';
  END IF;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT s.vehicle_id, v.owner_person_id, v.is_electric, vt.name,
         COALESCE(p.dormitory_resident, FALSE)
    INTO v_vehicle, v_owner, v_electric, v_vehicle_type, v_resident
  FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
  JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
  LEFT JOIN persons p ON p.person_id = v.owner_person_id
  WHERE s.session_id = p_session_id AND s.exit_time IS NULL FOR UPDATE OF s;
  IF v_vehicle IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking area: open session not found'; END IF;
  SELECT area_type INTO v_area_type FROM parking_areas WHERE area_id = p_area_id AND status = 'ACTIVE';
  IF v_area_type IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking area is inactive or missing'; END IF;
  IF v_area_type = 'CAR' AND v_vehicle_type <> 'CAR' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'this area is designated for cars';
  ELSEIF v_area_type = 'MOTORCYCLE' AND v_vehicle_type <> 'MOTORCYCLE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'this area is designated for motorbikes';
  ELSEIF v_area_type IN ('EV','EV_CHARGING') AND NOT v_electric THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'EV parking and charging areas are for electric vehicles';
  ELSEIF v_area_type = 'DORMITORY' AND NOT (v_vehicle_type = 'MOTORCYCLE' OR v_vehicle_type = 'CAR') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle type is not eligible for dormitory parking';
  ELSEIF v_area_type = 'DORMITORY' AND NOT v_resident THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'dormitory parking is reserved for verified resident students';
  END IF;
  INSERT INTO parking_area_assignments (session_id, vehicle_id, area_id, assigned_by)
    VALUES (p_session_id, v_vehicle, p_area_id, p_guard_user_id);
  COMMIT;
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_record_improper_parking(
  IN p_guard_user_id INT UNSIGNED,
  IN p_session_id BIGINT UNSIGNED,
  IN p_details VARCHAR(255),
  OUT p_violation_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_vehicle_type VARCHAR(30) DEFAULT NULL;
  DECLARE v_period INT UNSIGNED DEFAULT 1;
  DECLARE v_fee INT UNSIGNED;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  SET p_violation_id = NULL;
  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') OR NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking violation: active guard required';
  END IF;
  IF NOW(3) < '2027-01-04 00:00:00' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking policy is effective from 4 January 2027';
  END IF;
  IF p_details IS NULL OR TRIM(p_details) = '' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'describe the improper parking instance';
  END IF;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT s.vehicle_id, vt.name INTO v_vehicle, v_vehicle_type
  FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
  JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
  WHERE s.session_id = p_session_id AND s.exit_time IS NULL FOR UPDATE OF s;
  IF v_vehicle IS NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'open parking session not found'; END IF;
  SELECT COALESCE(MAX(period_no), 0) + 1 INTO v_period FROM parking_violations
    WHERE session_id = p_session_id AND violation_type = 'IMPROPER_PARKING' FOR UPDATE;
  IF v_vehicle_type = 'CAR' THEN SET v_fee = 120000;
  ELSEIF v_vehicle_type = 'MOTORCYCLE' THEN SET v_fee = 50000;
  ELSE SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking fee is undefined for this vehicle category'; END IF;
  INSERT INTO parking_violations
    (session_id, vehicle_id, violation_type, period_no, recorded_by, fee_vnd, details)
  VALUES (p_session_id, v_vehicle, 'IMPROPER_PARKING', v_period, p_guard_user_id, v_fee, TRIM(p_details));
  SET p_violation_id = LAST_INSERT_ID();
  COMMIT;
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_notify_parking_violation(
  IN p_guard_user_id INT UNSIGNED,
  IN p_violation_id BIGINT UNSIGNED)
SQL SECURITY DEFINER
BEGIN
  DECLARE v_notified DATETIME(3) DEFAULT NULL;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  IF NOT fn_user_has_role(p_guard_user_id, 'GUARD') OR NOT fn_is_app_actor(p_guard_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking notice: active guard required';
  END IF;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SELECT notified_at INTO v_notified FROM parking_violations
    WHERE violation_id = p_violation_id FOR UPDATE;
  IF v_notified IS NULL THEN
    UPDATE parking_violations SET notified_at = NOW(3), notified_by = p_guard_user_id
      WHERE violation_id = p_violation_id AND notified_at IS NULL;
  ELSE
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner has already been notified for this violation';
  END IF;
  COMMIT;
END//

-- Records every overstay period of one session that has started by p_at. Shared by the scheduled
-- job (vehicles inside) and the exit trigger, so both judge a stay in the same way. The unique key
-- (session, type, period) makes a repeated call harmless. No COMMIT: it also runs inside a trigger.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_record_overstay(
  IN p_session_id BIGINT UNSIGNED,
  IN p_at DATETIME(3))
SQL SECURITY DEFINER
BEGIN
  DECLARE v_vehicle INT UNSIGNED DEFAULT NULL;
  DECLARE v_vehicle_type VARCHAR(30) DEFAULT NULL;
  DECLARE v_limit DATETIME(3) DEFAULT NULL;
  DECLARE v_registered, v_exempt BOOLEAN DEFAULT FALSE;
  DECLARE v_period, v_total BIGINT UNSIGNED DEFAULT 0;

  -- COALESCE around the area test: with no area assigned it is NULL, which would skip the
  -- fee. A resident is exempt only while the vehicle is recorded in the dormitory lot.
  SELECT s.vehicle_id, vt.name, r.registration_id IS NOT NULL,
         GREATEST(COALESCE(r.expected_exit_at, s.entry_time + INTERVAL 1 DAY), s.entry_time + INTERVAL 1 DAY),
         COALESCE(p.dormitory_resident, FALSE) AND COALESCE(
           (SELECT pa.area_type FROM parking_area_assignments a JOIN parking_areas pa ON pa.area_id = a.area_id
             WHERE a.session_id = s.session_id ORDER BY a.assignment_id DESC LIMIT 1) = 'DORMITORY', FALSE)
    INTO v_vehicle, v_vehicle_type, v_registered, v_limit, v_exempt
  FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
  JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
  LEFT JOIN persons p ON p.person_id = v.owner_person_id
  LEFT JOIN parking_registrations r ON r.session_id = s.session_id
  WHERE s.session_id = p_session_id AND s.entry_time >= '2027-01-04 00:00:00';

  IF v_vehicle IS NOT NULL AND NOT v_exempt AND v_vehicle_type IN ('CAR', 'MOTORCYCLE') AND p_at > v_limit THEN
    SET v_total = FLOOR(TIMESTAMPDIFF(SECOND, v_limit, p_at) / 86400) + 1;
    WHILE v_period < v_total DO
      SET v_period = v_period + 1;
      INSERT IGNORE INTO parking_violations
        (session_id, vehicle_id, violation_type, period_no, recorded_by, fee_vnd, details)
      VALUES (p_session_id, v_vehicle, 'UNREGISTERED_OVERSTAY', v_period, 0,
              IF(v_vehicle_type = 'CAR', 120000, 50000),
              IF(v_registered, 'Stayed past the registered exit; each additional 24-hour period is counted',
                 'Over 24 hours without advance registration; each additional 24-hour period is counted'));
    END WHILE;
  END IF;
END//

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_job_parking_violations()
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3) DEFAULT NOW(3);
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE v_session BIGINT UNSIGNED;
  DECLARE due CURSOR FOR
    SELECT session_id FROM parking_sessions
    WHERE exit_time IS NULL AND entry_time >= '2027-01-04 00:00:00' AND entry_time < v_now - INTERVAL 1 DAY;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  OPEN due;
  COMMIT;
  each_due: LOOP
    FETCH due INTO v_session;
    IF v_done THEN LEAVE each_due; END IF;
    CALL sp_record_overstay(v_session, v_now);
    COMMIT;
    SET v_done = FALSE;
  END LOOP;
  CLOSE due;
END//

-- The job runs once a minute and sees only vehicles inside: without this, a vehicle that leaves
-- between its limit and the next run would not be recorded.
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_session_exit_overstay
AFTER UPDATE ON parking_sessions FOR EACH ROW
BEGIN
  IF OLD.exit_time IS NULL AND NEW.exit_time IS NOT NULL THEN
    CALL sp_record_overstay(NEW.session_id, NEW.exit_time);
  END IF;
END//

-- Link exactly one pre-filed registration to the matching gate session: the vehicle may come up
-- to two hours early, or late at any time before the registered exit.
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_session_registration
AFTER INSERT ON parking_sessions FOR EACH ROW
BEGIN
  UPDATE parking_registrations SET session_id = NEW.session_id
   WHERE vehicle_id = NEW.vehicle_id AND session_id IS NULL
     AND NEW.entry_time >= expected_entry_at - INTERVAL 2 HOUR AND NEW.entry_time < expected_exit_at
     AND registered_at <= notice_deadline_at
   ORDER BY registered_at DESC, registration_id DESC LIMIT 1;
END//

-- Append-only location and registration facts, each tied to the guard actor.
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_parking_registration_upd
AFTER UPDATE ON parking_registrations FOR EACH ROW
BEGIN
  IF NOT (NEW.session_id <=> OLD.session_id) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (OLD.registered_by, 'parking_registrations', OLD.registration_id, 'UPDATE',
      JSON_OBJECT('session_id', OLD.session_id), JSON_OBJECT('session_id', NEW.session_id));
  ELSE                                   -- filed again before any visit used it
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (NEW.registered_by, 'parking_registrations', OLD.registration_id, 'UPDATE',
      JSON_OBJECT('expected_entry_at', OLD.expected_entry_at, 'expected_exit_at', OLD.expected_exit_at,
        'notice_deadline_at', OLD.notice_deadline_at, 'registered_at', OLD.registered_at,
        'registered_by', OLD.registered_by),
      JSON_OBJECT('expected_entry_at', NEW.expected_entry_at, 'expected_exit_at', NEW.expected_exit_at,
        'notice_deadline_at', NEW.notice_deadline_at, 'registered_at', NEW.registered_at,
        'registered_by', NEW.registered_by));
  END IF;
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_parking_registration_ins
AFTER INSERT ON parking_registrations FOR EACH ROW
BEGIN
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (NEW.registered_by, 'parking_registrations', NEW.registration_id, 'INSERT', NULL,
    JSON_OBJECT('vehicle_id', NEW.vehicle_id, 'session_id', NEW.session_id,
      'expected_entry_at', NEW.expected_entry_at, 'expected_exit_at', NEW.expected_exit_at,
      'notice_deadline_at', NEW.notice_deadline_at, 'registered_at', NEW.registered_at));
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_parking_assignment_ins
AFTER INSERT ON parking_area_assignments FOR EACH ROW
BEGIN
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (NEW.assigned_by, 'parking_area_assignments', NEW.assignment_id, 'INSERT', NULL,
    JSON_OBJECT('session_id', NEW.session_id, 'area_id', NEW.area_id, 'assigned_at', NEW.assigned_at));
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_parking_violation_ins
AFTER INSERT ON parking_violations FOR EACH ROW
BEGIN
  INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
  VALUES (NEW.recorded_by, 'parking_violations', NEW.violation_id, 'INSERT', NULL,
    JSON_OBJECT('session_id', NEW.session_id, 'violation_type', NEW.violation_type,
      'period_no', NEW.period_no, 'fee_vnd', NEW.fee_vnd, 'fee_fund', NEW.fee_fund,
      'notified_at', NEW.notified_at, 'details', NEW.details));
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_parking_violation_upd
AFTER UPDATE ON parking_violations FOR EACH ROW
BEGIN
  IF NOT (NEW.relocated_at <=> OLD.relocated_at) OR NOT (NEW.relocation_cost_vnd <=> OLD.relocation_cost_vnd)
     OR NOT (NEW.notified_at <=> OLD.notified_at) OR NOT (NEW.notified_by <=> OLD.notified_by) THEN
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (IF(NOT (NEW.notified_at <=> OLD.notified_at), NEW.notified_by, fn_audit_actor()),
      'parking_violations', NEW.violation_id, 'UPDATE',
      JSON_OBJECT('notified_at', OLD.notified_at, 'relocated_at', OLD.relocated_at,
        'relocation_cost_vnd', OLD.relocation_cost_vnd),
      JSON_OBJECT('notified_at', NEW.notified_at, 'relocated_at', NEW.relocated_at,
        'relocation_cost_vnd', NEW.relocation_cost_vnd,
        'owner_bears_cost', IF(NEW.relocation_cost_vnd IS NULL, CAST('false' AS JSON), CAST('true' AS JSON))));
  END IF;
END//

CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_registrations_locked
BEFORE UPDATE ON parking_registrations FOR EACH ROW
BEGIN
  IF OLD.session_id IS NULL AND NEW.session_id IS NULL THEN
    -- filed again: only by the acting guard, for the same vehicle
    IF NOT (NEW.registration_id <=> OLD.registration_id) OR NOT (NEW.vehicle_id <=> OLD.vehicle_id)
       OR NOT fn_is_app_actor(NEW.registered_by) OR NOT fn_user_has_role(NEW.registered_by, 'GUARD') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking registrations: only a guard may file a pending registration again';
    END IF;
  ELSEIF NOT (OLD.session_id IS NULL AND NEW.session_id IS NOT NULL)
     OR NOT (NEW.registration_id <=> OLD.registration_id)
     OR NOT (NEW.vehicle_id <=> OLD.vehicle_id)
     OR NOT (NEW.expected_entry_at <=> OLD.expected_entry_at)
     OR NOT (NEW.expected_exit_at <=> OLD.expected_exit_at)
     OR NOT (NEW.notice_deadline_at <=> OLD.notice_deadline_at)
     OR NOT (NEW.registered_at <=> OLD.registered_at)
     OR NOT (NEW.registered_by <=> OLD.registered_by) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking registrations: only one automatic session link is allowed';
  END IF;
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_registrations_no_delete
BEFORE DELETE ON parking_registrations FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking registrations: historical records cannot be deleted'//

CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_area_assignments_no_update
BEFORE UPDATE ON parking_area_assignments FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking area assignments: append-only history'//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_area_assignments_no_delete
BEFORE DELETE ON parking_area_assignments FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking area assignments: append-only history'//

CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_violations_locked
BEFORE UPDATE ON parking_violations FOR EACH ROW
BEGIN
  IF NOT (NEW.violation_id <=> OLD.violation_id) OR NOT (NEW.session_id <=> OLD.session_id)
     OR NOT (NEW.vehicle_id <=> OLD.vehicle_id) OR NOT (NEW.violation_type <=> OLD.violation_type)
     OR NOT (NEW.period_no <=> OLD.period_no) OR NOT (NEW.occurred_at <=> OLD.occurred_at)
     OR NOT (NEW.recorded_by <=> OLD.recorded_by) OR NOT (NEW.fee_vnd <=> OLD.fee_vnd)
     OR NOT (NEW.fee_fund <=> OLD.fee_fund) OR NOT (NEW.details <=> OLD.details) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking violations: incident and fee snapshots are immutable';
  END IF;
  IF NOT (NEW.notified_at <=> OLD.notified_at) OR NOT (NEW.notified_by <=> OLD.notified_by) THEN
    IF OLD.notified_at IS NOT NULL OR NEW.notified_at IS NULL OR NEW.notified_by IS NULL
       OR NOT fn_is_app_actor(NEW.notified_by) OR NOT fn_user_has_role(NEW.notified_by, 'GUARD')
       OR NOT (NEW.relocated_at <=> OLD.relocated_at)
       OR NOT (NEW.relocation_cost_vnd <=> OLD.relocation_cost_vnd) THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking notice: only a guard may record one notice';
    END IF;
  ELSEIF NOT (NEW.relocated_at <=> OLD.relocated_at) OR NOT (NEW.relocation_cost_vnd <=> OLD.relocation_cost_vnd) THEN
    IF OLD.notified_at IS NULL OR NEW.relocated_at IS NULL OR NEW.relocation_cost_vnd IS NULL
       OR NOT fn_is_app_actor(@app_user_id) OR NOT fn_user_has_role(@app_user_id, 'ADMIN') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'relocation: active admin and prior owner notice required';
    END IF;
  END IF;
END//
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_parking_violations_no_delete
BEFORE DELETE ON parking_violations FOR EACH ROW
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'parking violations: historical records cannot be deleted'//

-- Audit policy classification changes without recording phone ciphertext.
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_vehicle_policy_upd
AFTER UPDATE ON vehicles FOR EACH ROW
BEGIN
  DECLARE v_actor INT UNSIGNED;
  IF NOT (NEW.is_electric <=> OLD.is_electric)
     OR NOT (NEW.campus_service <=> OLD.campus_service)
     OR NOT (NEW.battery_type <=> OLD.battery_type)
     OR NOT (NEW.required_charger_type <=> OLD.required_charger_type) THEN
    IF @app_user_id IS NULL THEN
      SET v_actor = fn_audit_actor();
    ELSEIF fn_is_app_actor(@app_user_id)
       AND (fn_user_has_role(@app_user_id, 'ADMIN') OR fn_user_has_role(@app_user_id, 'GUARD')) THEN
      SET v_actor = @app_user_id;
    ELSE
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'vehicle policy audit: active admin or guard required';
    END IF;
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (v_actor, 'vehicles', NEW.vehicle_id, 'UPDATE',
      JSON_OBJECT('is_electric', OLD.is_electric, 'campus_service', OLD.campus_service,
        'battery_type_set', IF(OLD.battery_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON)),
        'charger_type_set', IF(OLD.required_charger_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON))),
      JSON_OBJECT('is_electric', NEW.is_electric, 'campus_service', NEW.campus_service,
        'battery_type_set', IF(NEW.battery_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON)),
        'charger_type_set', IF(NEW.required_charger_type IS NULL, CAST('false' AS JSON), CAST('true' AS JSON))));
  END IF;
END//

-- Student residence status is admin-verified and historical audit data records only the flag.
CREATE DEFINER = 'cf_definer'@'localhost' TRIGGER trg_audit_person_dormitory_upd
AFTER UPDATE ON persons FOR EACH ROW
BEGIN
  IF NOT (NEW.dormitory_resident <=> OLD.dormitory_resident) THEN
    IF NEW.dormitory_resident AND NOT EXISTS (
      SELECT 1 FROM person_types WHERE person_type_id = NEW.person_type_id AND name = 'STUDENT') THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a student can be marked as a dormitory resident';
    END IF;
    INSERT INTO audit_logs (changed_by, table_name, record_id, action, old_value, new_value)
    VALUES (fn_audit_actor(), 'persons', NEW.person_id, 'UPDATE',
      JSON_OBJECT('dormitory_resident', OLD.dormitory_resident),
      JSON_OBJECT('dormitory_resident', NEW.dormitory_resident));
  END IF;
END//

DELIMITER ;

CREATE VIEW v_guard_parking_areas AS
SELECT area_id, area_name, area_type FROM parking_areas WHERE status = 'ACTIVE';

CREATE VIEW v_guard_parking_operations AS
SELECT s.session_id, s.vehicle_id, v.plate_masked, vt.name AS vehicle_type,
       s.entry_time, p.person_type_id, COALESCE(p.dormitory_resident, FALSE) AS dormitory_resident,
       v.is_electric, v.campus_service, v.battery_type, v.required_charger_type,
       (SELECT pa.area_name FROM parking_area_assignments a JOIN parking_areas pa ON pa.area_id = a.area_id
         WHERE a.session_id = s.session_id ORDER BY a.assignment_id DESC LIMIT 1) AS area_name,
       (SELECT r.expected_exit_at FROM parking_registrations r WHERE r.session_id = s.session_id
         ORDER BY r.registration_id DESC LIMIT 1) AS registered_until,
       (SELECT COUNT(*) FROM parking_violations pv WHERE pv.session_id = s.session_id) AS violation_count
FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
LEFT JOIN persons p ON p.person_id = v.owner_person_id
WHERE s.exit_time IS NULL;

CREATE VIEW v_guard_contact_phones AS
SELECT s.session_id, vt.name AS vehicle_type,
       COALESCE(gp.visitor_phone_enc, p.phone_enc) AS phone_enc,
       IF(gp.visitor_phone_enc IS NOT NULL, 'guest_passes.visitor_phone_enc', 'persons.phone_enc') AS phone_column
FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
LEFT JOIN persons p ON p.person_id = v.owner_person_id
LEFT JOIN guest_passes gp ON gp.guest_pass_id = s.guest_pass_id
WHERE s.exit_time IS NULL AND vt.name = 'CAR';

CREATE VIEW v_guard_parking_violations AS
SELECT pv.violation_id, pv.session_id, v.plate_masked, pv.violation_type, pv.period_no,
       pv.occurred_at, pv.fee_vnd, pv.notified_at, pv.details
FROM parking_violations pv JOIN vehicles v ON v.vehicle_id=pv.vehicle_id
WHERE pv.notified_at IS NULL;

-- Select new tables for admins and expose only purpose-built guard views / stored routines.
