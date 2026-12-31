-- Standalone deployment of the CampusFlow parking-policy scheduler.
-- Preflight the existing event definition before running this file.
USE campusflow;

CREATE EVENT ev_parking_policy_violations
  ON SCHEDULE EVERY 1 MINUTE
  COMMENT 'records every unregistered 24-hour overstay period'
  DO CALL sp_job_parking_violations();
