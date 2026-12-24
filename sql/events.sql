-- =====================================================================
-- CampusFlow — event schedule (FR13): runs the jobs of jobs.sql every minute
--   mysql -u root campusflow < events.sql
-- Needs event_scheduler = ON (the MySQL 8 default):  SHOW VARIABLES LIKE 'event_scheduler';
-- Errors of a run go to the server's error log. The tests do not load this file: they move the
-- clock, and events running on the real clock would change their rows.
-- =====================================================================
USE campusflow;

DROP EVENT IF EXISTS ev_session_alerts;
DROP EVENT IF EXISTS ev_revoke_expired_codes;

CREATE EVENT ev_session_alerts
  ON SCHEDULE EVERY 1 MINUTE
  COMMENT 'OVERSTAY and EXPIRED_PASS alerts, once per session'
  DO CALL sp_job_session_alerts();

CREATE EVENT ev_revoke_expired_codes
  ON SCHEDULE EVERY 1 MINUTE
  COMMENT 'revokes access codes past expires_at'
  DO CALL sp_job_revoke_expired_codes();
