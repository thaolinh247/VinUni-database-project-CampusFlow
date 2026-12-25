-- =====================================================================
-- CampusFlow — scheduled jobs (FR13), as procedures
-- Run after procedures.sql:  mysql -u root campusflow < jobs.sql
-- events.sql runs them every minute; the tests call them directly (T1-T3, C12, R32).
-- Granted to no role. Both follow the conventions of procedures.sql: READ COMMITTED, lock order
-- vehicle -> session -> code / pass, NOW(3) read once.
--
-- Candidates are read without a lock, then each one is locked, checked again and committed on
-- its own, so a job never holds more than one vehicle and never blocks the gates for long.
-- On an error (e.g. a deadlock) the current candidate is rolled back and the job stops; what it
-- had committed stays, and the next run picks up the rest.
-- =====================================================================
USE campusflow;

DROP PROCEDURE IF EXISTS sp_job_session_alerts;
DROP PROCEDURE IF EXISTS sp_job_revoke_expired_codes;

DELIMITER //

-- OVERSTAY and EXPIRED_PASS for sessions still open; each at most once per session, even after
-- the alert is resolved. Same rules as the views (overstay) and sp_exit (expired pass).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_job_session_alerts()
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3) DEFAULT NOW(3);
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE v_session, v_open BIGINT UNSIGNED;
  DECLARE v_vehicle, v_locked INT UNSIGNED;
  DECLARE v_type VARCHAR(20);
  DECLARE due CURSOR FOR
    SELECT s.session_id, s.vehicle_id, 'OVERSTAY'
    FROM parking_sessions s
    WHERE s.exit_time IS NULL AND s.applied_max_dwell_minutes IS NOT NULL
      AND v_now > s.entry_time + INTERVAL s.applied_max_dwell_minutes MINUTE
      AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.session_id = s.session_id AND a.alert_type = 'OVERSTAY')
    UNION ALL
    SELECT s.session_id, s.vehicle_id, 'EXPIRED_PASS'
    FROM parking_sessions s JOIN guest_passes gp ON gp.guest_pass_id = s.guest_pass_id
    WHERE s.exit_time IS NULL AND gp.valid_until <= v_now
      AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.session_id = s.session_id AND a.alert_type = 'EXPIRED_PASS');
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  OPEN due;
  COMMIT;

  each_due: LOOP
    FETCH due INTO v_session, v_vehicle, v_type;
    IF v_done THEN LEAVE each_due; END IF;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SELECT vehicle_id INTO v_locked FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
    -- the vehicle may have left while we waited: then there is nothing to report
    SET v_open = NULL;
    SELECT session_id INTO v_open FROM parking_sessions
    WHERE session_id = v_session AND open_flag = 1 FOR UPDATE;
    IF v_open IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM alerts WHERE session_id = v_session AND alert_type = v_type) THEN
      INSERT INTO alerts (session_id, alert_type, created_at) VALUES (v_session, v_type, v_now);
    END IF;
    COMMIT;
    SET v_done = FALSE;                    -- a SELECT ... INTO without a row also sets it
  END LOOP;
  CLOSE due;
END//

-- Cleanup only: the gate rejects an expired code with or without it. revoked_at >= expires_at,
-- so the code keeps being reported as CODE_EXPIRED / EXPIRED, not REVOKED (test R32).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_job_revoke_expired_codes()
SQL SECURITY DEFINER
BEGIN
  DECLARE v_now DATETIME(3) DEFAULT NOW(3);
  DECLARE v_done BOOLEAN DEFAULT FALSE;
  DECLARE v_code, v_vehicle, v_locked INT UNSIGNED;
  DECLARE due CURSOR FOR
    SELECT code_id, vehicle_id FROM access_codes WHERE valid_flag = 1 AND expires_at <= v_now;
  DECLARE CONTINUE HANDLER FOR NOT FOUND SET v_done = TRUE;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  COMMIT;
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  OPEN due;
  COMMIT;

  each_due: LOOP
    FETCH due INTO v_code, v_vehicle;
    IF v_done THEN LEAVE each_due; END IF;

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
    START TRANSACTION;
    SELECT vehicle_id INTO v_locked FROM vehicles WHERE vehicle_id = v_vehicle FOR UPDATE;
    UPDATE access_codes SET revoked_at = v_now WHERE code_id = v_code AND valid_flag = 1;
    COMMIT;
    SET v_done = FALSE;
  END LOOP;
  CLOSE due;
END//

DELIMITER ;
