-- =====================================================================
-- CampusFlow — read paths for the web roles (ERD v3.3)
-- Run after procedures.sql and triggers.sql, then run roles.sql again
-- (this file drops and recreates its views / procedures, which drops their grants):
--   mysql -u root campusflow < views.sql
--
--   Guard    v_guard_*   masked plates only; no ciphertext, HMAC, email or phone
--   Analyst  v_an_*      no column that identifies a person or a vehicle
--   Owner    sp_owner_*  procedures, not views: a view cannot know who is asking.
--                        Role OWNER + @app_user_id checked; only the caller's vehicles.
--   Login    sp_auth_lookup  the one thing the cf_auth account may run
-- Views run with the definer's rights (SQL SECURITY DEFINER, the default), so a role
-- needs SELECT on the view only, never on the tables behind it.
-- =====================================================================
USE campusflow;

DROP VIEW IF EXISTS v_guard_open_sessions, v_guard_recent_events, v_guard_open_alerts,
  v_guard_active_guest_passes, v_guard_lanes, v_guard_vehicle_types, v_guard_guest_types,
  v_an_sessions, v_an_events, v_an_alerts;
DROP PROCEDURE IF EXISTS sp_owner_vehicles;
DROP PROCEDURE IF EXISTS sp_owner_history;
DROP PROCEDURE IF EXISTS sp_owner_codes;
DROP PROCEDURE IF EXISTS sp_auth_lookup;

-- ---------------------------------------------------------------------
-- Guard: monitoring
-- ---------------------------------------------------------------------

-- Vehicles on campus now. credential: how the session was opened.
CREATE VIEW v_guard_open_sessions AS
SELECT s.session_id, s.vehicle_id, v.plate_masked, vt.name AS vehicle_type,
       pt.name AS person_type,
       IF(s.guest_pass_id IS NULL, 'PERMIT', 'GUEST_PASS') AS authorization,
       CASE WHEN s.entry_card_id IS NOT NULL THEN 'CARD'
            WHEN s.entry_code_id IS NOT NULL THEN 'CODE'
            WHEN s.guest_pass_id IS NOT NULL THEN 'GUEST_PASS'
            ELSE 'OVERRIDE' END AS credential,
       g.gate_name AS entry_gate, l.lane_name AS entry_lane, s.entry_time,
       TIMESTAMPDIFF(MINUTE, s.entry_time, NOW(3)) AS minutes_on_campus,
       s.applied_max_dwell_minutes AS max_dwell_minutes,
       (s.applied_max_dwell_minutes IS NOT NULL
        AND NOW(3) > s.entry_time + INTERVAL s.applied_max_dwell_minutes MINUTE) AS overstaying
FROM parking_sessions s
JOIN vehicles v       ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
JOIN person_types pt  ON pt.person_type_id = s.applied_person_type_id
JOIN gate_lanes l     ON l.lane_id = s.entry_lane_id
JOIN gates g          ON g.gate_id = l.gate_id
WHERE s.exit_time IS NULL;

-- Gate log of the last 24 hours (the app adds its own filters / LIMIT).
CREATE VIEW v_guard_recent_events AS
SELECT e.event_id, e.event_time, g.gate_name, l.lane_name, e.direction, e.result,
       e.reject_reason, v.plate_masked, e.session_id,
       (e.guard_user_id IS NOT NULL) AS is_override, e.override_reason
FROM gate_events e
JOIN gate_lanes l    ON l.lane_id = e.lane_id
JOIN gates g         ON g.gate_id = l.gate_id
LEFT JOIN vehicles v ON v.vehicle_id = e.vehicle_id
WHERE e.event_time >= NOW(3) - INTERVAL 1 DAY;

-- Alerts nobody has handled yet (resolve with sp_resolve_alert).
CREATE VIEW v_guard_open_alerts AS
SELECT a.alert_id, a.alert_type, a.created_at, a.session_id, a.event_id,
       COALESCE(vs.plate_masked, ve.plate_masked) AS plate_masked
FROM alerts a
LEFT JOIN parking_sessions s ON s.session_id = a.session_id
LEFT JOIN vehicles vs        ON vs.vehicle_id = s.vehicle_id
LEFT JOIN gate_events e      ON e.event_id = a.event_id
LEFT JOIN vehicles ve        ON ve.vehicle_id = e.vehicle_id
WHERE a.resolved_at IS NULL;

-- Guest passes that can still be used or are in use (no visitor phone).
CREATE VIEW v_guard_active_guest_passes AS
SELECT gp.guest_pass_id, v.plate_masked, gp.visitor_name, pt.name AS person_type,
       gp.issued_at, gp.valid_until,
       EXISTS (SELECT 1 FROM parking_sessions s
               WHERE s.guest_pass_id = gp.guest_pass_id AND s.exit_time IS NULL) AS on_campus,
       EXISTS (SELECT 1 FROM parking_sessions s WHERE s.guest_pass_id = gp.guest_pass_id) AS used
FROM guest_passes gp
JOIN vehicles v      ON v.vehicle_id = gp.vehicle_id
JOIN person_types pt ON pt.person_type_id = gp.person_type_id
WHERE gp.status = 'ACTIVE'
  AND (gp.valid_until > NOW(3)
       OR EXISTS (SELECT 1 FROM parking_sessions s
                  WHERE s.guest_pass_id = gp.guest_pass_id AND s.exit_time IS NULL));

-- ---------------------------------------------------------------------
-- Guard: lists for the forms (lane picker, guest pass form)
-- ---------------------------------------------------------------------
CREATE VIEW v_guard_lanes AS
SELECT l.lane_id, g.gate_id, g.gate_name, l.lane_name, l.direction
FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id
WHERE l.status = 'ACTIVE' AND g.status = 'ACTIVE';

CREATE VIEW v_guard_vehicle_types AS
SELECT vehicle_type_id, name FROM vehicle_types;

CREATE VIEW v_guard_guest_types AS
SELECT person_type_id, name FROM person_types WHERE name IN ('VISITOR', 'DELIVERY');

-- ---------------------------------------------------------------------
-- Analyst (names / columns to be confirmed with the reports owner)
-- Person type = the type captured at entry (applied_person_type_id), never the current one.
-- ---------------------------------------------------------------------

-- One row per session.
CREATE VIEW v_an_sessions AS
SELECT s.session_id, vt.name AS vehicle_type, pt.name AS person_type,
       IF(s.guest_pass_id IS NULL, 'PERMIT', 'GUEST_PASS') AS authorization,
       CASE WHEN s.entry_card_id IS NOT NULL THEN 'CARD'
            WHEN s.entry_code_id IS NOT NULL THEN 'CODE'
            WHEN s.guest_pass_id IS NOT NULL THEN 'GUEST_PASS'
            ELSE 'OVERRIDE' END AS entry_credential,
       gi.gate_name AS entry_gate, li.lane_name AS entry_lane, s.entry_time,
       go.gate_name AS exit_gate, lo.lane_name AS exit_lane, s.exit_time,
       TIMESTAMPDIFF(MINUTE, s.entry_time, s.exit_time) AS dwell_minutes,
       (s.exit_lane_id IS NOT NULL AND lo.gate_id <> li.gate_id) AS cross_gate,
       s.applied_max_dwell_minutes AS max_dwell_minutes,
       (s.applied_max_dwell_minutes IS NOT NULL
        AND COALESCE(s.exit_time, NOW(3)) > s.entry_time + INTERVAL s.applied_max_dwell_minutes MINUTE)
         AS overstayed
FROM parking_sessions s
JOIN vehicles v        ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt  ON vt.vehicle_type_id = v.vehicle_type_id
JOIN person_types pt   ON pt.person_type_id = s.applied_person_type_id
JOIN gate_lanes li     ON li.lane_id = s.entry_lane_id
JOIN gates gi          ON gi.gate_id = li.gate_id
LEFT JOIN gate_lanes lo ON lo.lane_id = s.exit_lane_id
LEFT JOIN gates go      ON go.gate_id = lo.gate_id;

-- One row per gate request, accepted or rejected.
CREATE VIEW v_an_events AS
SELECT e.event_id, e.event_time, g.gate_name, l.lane_name,
       COALESCE(
         (SELECT JSON_UNQUOTE(JSON_EXTRACT(a.old_value, '$.direction'))
          FROM audit_logs a
          WHERE a.table_name = 'gate_lanes' AND a.record_id = e.lane_id AND a.action = 'UPDATE'
            AND JSON_UNQUOTE(JSON_EXTRACT(a.old_value, '$.direction')) <>
                JSON_UNQUOTE(JSON_EXTRACT(a.new_value, '$.direction'))
            AND a.changed_at >= e.event_time
          ORDER BY a.changed_at, a.audit_id LIMIT 1),
         l.direction) AS lane_direction,
       e.direction, e.result, e.reject_reason, (e.guard_user_id IS NOT NULL) AS is_override
FROM gate_events e
JOIN gate_lanes l ON l.lane_id = e.lane_id
JOIN gates g      ON g.gate_id = l.gate_id;

CREATE VIEW v_an_alerts AS
SELECT alert_id, alert_type, created_at, resolved_at,
       TIMESTAMPDIFF(MINUTE, created_at, resolved_at) AS minutes_to_resolve
FROM alerts;

DELIMITER //

-- ---------------------------------------------------------------------
-- Owner (FR9, FR11): only the caller's vehicles; history only for sessions that have a
-- permit, so guest-pass visits from before the vehicle was registered never show.
-- ---------------------------------------------------------------------

CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_owner_vehicles(IN p_owner_user_id INT UNSIGNED)
SQL SECURITY DEFINER
READS SQL DATA
BEGIN
  IF NOT fn_user_has_role(p_owner_user_id, 'OWNER') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner vehicles: caller is not an active OWNER account';
  END IF;
  IF NOT fn_is_app_actor(p_owner_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner vehicles: caller does not match @app_user_id';
  END IF;
  SELECT v.vehicle_id, v.plate_masked, vt.name AS vehicle_type,
         p.permit_id, p.status AS permit_status, p.valid_from, p.valid_until,
         EXISTS (SELECT 1 FROM parking_sessions s
                 WHERE s.vehicle_id = v.vehicle_id AND s.exit_time IS NULL) AS on_campus
  FROM app_users u
  JOIN vehicles v       ON v.owner_person_id = u.person_id AND v.status = 'ACTIVE'
  JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id
  LEFT JOIN permits p   ON p.vehicle_id = v.vehicle_id AND p.status <> 'REVOKED'
                       AND p.valid_from <= NOW() AND (p.valid_until IS NULL OR p.valid_until > NOW())
  WHERE u.user_id = p_owner_user_id
  ORDER BY v.vehicle_id;
END//

-- p_from / p_to: entry_time range [p_from, p_to); NULL = open. At most 500 rows, newest first.
-- RETIRED rows of the owner are included: a row never changes owner, so those sessions are theirs.
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_owner_history(IN p_owner_user_id INT UNSIGNED,
                                  IN p_from DATETIME, IN p_to DATETIME)
SQL SECURITY DEFINER
READS SQL DATA
BEGIN
  IF NOT fn_user_has_role(p_owner_user_id, 'OWNER') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner history: caller is not an active OWNER account';
  END IF;
  IF NOT fn_is_app_actor(p_owner_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner history: caller does not match @app_user_id';
  END IF;
  SELECT s.session_id, v.vehicle_id, v.plate_masked,
         gi.gate_name AS entry_gate, s.entry_time, go.gate_name AS exit_gate, s.exit_time,
         CASE WHEN s.entry_card_id IS NOT NULL THEN 'CARD'
              WHEN s.entry_code_id IS NOT NULL THEN 'CODE'
              ELSE 'OVERRIDE' END AS entry_credential,
         TIMESTAMPDIFF(MINUTE, s.entry_time, s.exit_time) AS dwell_minutes
  FROM app_users u
  JOIN vehicles v         ON v.owner_person_id = u.person_id
  JOIN parking_sessions s ON s.vehicle_id = v.vehicle_id AND s.permit_id IS NOT NULL
  JOIN gate_lanes li      ON li.lane_id = s.entry_lane_id
  JOIN gates gi           ON gi.gate_id = li.gate_id
  LEFT JOIN gate_lanes lo ON lo.lane_id = s.exit_lane_id
  LEFT JOIN gates go      ON go.gate_id = lo.gate_id
  WHERE u.user_id = p_owner_user_id
    AND (p_from IS NULL OR s.entry_time >= p_from)
    AND (p_to IS NULL OR s.entry_time < p_to)
  ORDER BY s.entry_time DESC
  LIMIT 500;
END//

-- Codes of the caller's ACTIVE vehicles, newest first (never the code HMAC).
-- state follows the gate: a code revoked after it had expired is EXPIRED, not REVOKED (test R32).
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_owner_codes(IN p_owner_user_id INT UNSIGNED)
SQL SECURITY DEFINER
READS SQL DATA
BEGIN
  IF NOT fn_user_has_role(p_owner_user_id, 'OWNER') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner codes: caller is not an active OWNER account';
  END IF;
  IF NOT fn_is_app_actor(p_owner_user_id) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'owner codes: caller does not match @app_user_id';
  END IF;
  SELECT a.code_id, v.vehicle_id, v.plate_masked, a.code_type, a.created_at, a.expires_at,
         CASE WHEN a.used_at IS NOT NULL THEN 'USED'
              WHEN a.revoked_at < a.expires_at THEN 'REVOKED'
              WHEN a.expires_at <= NOW(3) THEN 'EXPIRED'
              ELSE 'VALID' END AS state
  FROM app_users u
  JOIN vehicles v     ON v.owner_person_id = u.person_id AND v.status = 'ACTIVE'
  JOIN access_codes a ON a.vehicle_id = v.vehicle_id
  WHERE u.user_id = p_owner_user_id
  ORDER BY a.created_at DESC
  LIMIT 50;
END//

-- ---------------------------------------------------------------------
-- Login (cf_auth account only). Returns one row only for an active account of an ACTIVE
-- person, never for the system actor; anything else returns no row, exactly like an
-- unknown username, so the response does not reveal which accounts exist.
-- The app verifies the bcrypt hash and then uses the pool of the returned role.
-- ---------------------------------------------------------------------
CREATE DEFINER = 'cf_definer'@'localhost' PROCEDURE sp_auth_lookup(IN p_username VARCHAR(50))
SQL SECURITY DEFINER
READS SQL DATA
BEGIN
  SELECT u.user_id, u.role, u.password_hash
  FROM app_users u JOIN persons p ON p.person_id = u.person_id
  WHERE u.username = p_username AND u.is_active AND p.status = 'ACTIVE' AND u.user_id <> 0;
END//

DELIMITER ;
