CREATE VIEW v_guard_open_sessions AS
SELECT s.session_id, s.vehicle_id,
  v.plate_masked, vt.name AS vehicle_type,
       pt.name AS person_type,
       IF(s.guest_pass_id IS NULL, 'PERMIT',
         'GUEST_PASS') AS authorization,
       CASE WHEN s.entry_card_id IS NOT NULL
         THEN 'CARD'
        WHEN s.entry_code_id IS NOT NULL THEN
          'CODE'
        WHEN s.guest_pass_id IS NOT NULL THEN
          'GUEST_PASS'
        ELSE 'OVERRIDE' END AS credential,
       g.gate_name AS entry_gate, l.lane_name AS
         entry_lane, s.entry_time,
       TIMESTAMPDIFF(MINUTE, s.entry_time,
         NOW(3)) AS minutes_on_campus,
       s.applied_max_dwell_minutes AS
         max_dwell_minutes,
       (s.applied_max_dwell_minutes IS NOT NULL
        AND NOW(3) > s.entry_time + INTERVAL
          s.applied_max_dwell_minutes MINUTE) AS
          overstaying
FROM parking_sessions s
JOIN vehicles v ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt ON vt.vehicle_type_id =
  v.vehicle_type_id
JOIN person_types pt ON pt.person_type_id =
  s.applied_person_type_id
JOIN gate_lanes l ON l.lane_id = s.entry_lane_id
JOIN gates g ON g.gate_id = l.gate_id
WHERE s.exit_time IS NULL;

CREATE VIEW v_guard_recent_events AS
SELECT e.event_id, e.event_time, g.gate_name,
  l.lane_name, e.direction, e.result,
       e.reject_reason, v.plate_masked,
         e.session_id,
       (e.guard_user_id IS NOT NULL) AS
         is_override, e.override_reason
FROM gate_events e
JOIN gate_lanes l ON l.lane_id = e.lane_id
JOIN gates g ON g.gate_id = l.gate_id
LEFT JOIN vehicles v ON v.vehicle_id =
  e.vehicle_id
WHERE e.event_time >= NOW(3) - INTERVAL 1 DAY;

CREATE VIEW v_guard_open_alerts AS
SELECT a.alert_id, a.alert_type, a.created_at,
  a.session_id, a.event_id,
       COALESCE(vs.plate_masked,
         ve.plate_masked) AS plate_masked
FROM alerts a
LEFT JOIN parking_sessions s ON s.session_id =
  a.session_id
LEFT JOIN vehicles vs ON vs.vehicle_id =
  s.vehicle_id
LEFT JOIN gate_events e ON e.event_id =
  a.event_id
LEFT JOIN vehicles ve ON ve.vehicle_id =
  e.vehicle_id
WHERE a.resolved_at IS NULL;

CREATE VIEW v_guard_active_guest_passes AS
SELECT gp.guest_pass_id, v.plate_masked,
  gp.visitor_name, pt.name AS person_type,
       gp.issued_at, gp.valid_until,
       EXISTS (SELECT 1 FROM parking_sessions s
        WHERE s.guest_pass_id = gp.guest_pass_id
          AND s.exit_time IS NULL) AS on_campus
FROM guest_passes gp
JOIN vehicles v ON v.vehicle_id = gp.vehicle_id
JOIN person_types pt ON pt.person_type_id =
  gp.person_type_id
WHERE gp.status = 'ACTIVE'
  AND (gp.valid_until > NOW(3)
       OR EXISTS (SELECT 1 FROM parking_sessions
         s
        WHERE s.guest_pass_id = gp.guest_pass_id
          AND s.exit_time IS NULL));

CREATE VIEW v_guard_lanes AS
SELECT l.lane_id, g.gate_id, g.gate_name,
  l.lane_name, l.direction
FROM gate_lanes l JOIN gates g ON g.gate_id =
  l.gate_id
WHERE l.status = 'ACTIVE' AND g.status =
  'ACTIVE';

CREATE VIEW v_guard_vehicle_types AS
SELECT vehicle_type_id, name FROM vehicle_types;

CREATE VIEW v_guard_guest_types AS
SELECT person_type_id, name FROM person_types
  WHERE name IN ('VISITOR', 'DELIVERY');

CREATE VIEW v_an_sessions AS
SELECT s.session_id, vt.name AS vehicle_type,
  pt.name AS person_type,
       IF(s.guest_pass_id IS NULL, 'PERMIT',
         'GUEST_PASS') AS authorization,
       CASE WHEN s.entry_card_id IS NOT NULL
         THEN 'CARD'
        WHEN s.entry_code_id IS NOT NULL THEN
          'CODE'
        WHEN s.guest_pass_id IS NOT NULL THEN
          'GUEST_PASS'
        ELSE 'OVERRIDE' END AS entry_credential,
       gi.gate_name AS entry_gate, li.lane_name
         AS entry_lane, s.entry_time,
       go.gate_name AS exit_gate, lo.lane_name
         AS exit_lane, s.exit_time,
       TIMESTAMPDIFF(MINUTE, s.entry_time,
         s.exit_time) AS dwell_minutes,
       (s.exit_lane_id IS NOT NULL AND
         lo.gate_id <> li.gate_id) AS cross_gate,
       s.applied_max_dwell_minutes AS
         max_dwell_minutes,
       (s.applied_max_dwell_minutes IS NOT NULL
        AND COALESCE(s.exit_time, NOW(3)) >
          s.entry_time + INTERVAL
          s.applied_max_dwell_minutes MINUTE)
        AS overstayed
FROM parking_sessions s
JOIN vehicles v ON v.vehicle_id = s.vehicle_id
JOIN vehicle_types vt ON vt.vehicle_type_id =
  v.vehicle_type_id
JOIN person_types pt ON pt.person_type_id =
  s.applied_person_type_id
JOIN gate_lanes li ON li.lane_id =
  s.entry_lane_id
JOIN gates gi ON gi.gate_id = li.gate_id
LEFT JOIN gate_lanes lo ON lo.lane_id =
  s.exit_lane_id
LEFT JOIN gates go ON go.gate_id = lo.gate_id;

CREATE VIEW v_an_events AS
SELECT e.event_id, e.event_time, g.gate_name,
  l.lane_name,
       COALESCE(
        (SELECT
          JSON_UNQUOTE(JSON_EXTRACT(a.old_value,
          '$.direction'))
        FROM audit_logs a
        WHERE a.table_name = 'gate_lanes' AND
          a.record_id = e.lane_id AND a.action =
          'UPDATE'
        AND
          JSON_UNQUOTE(JSON_EXTRACT(a.old_value,
          '$.direction')) <>
        JSON_UNQUOTE(JSON_EXTRACT(a.new_value,
          '$.direction'))
        AND a.changed_at >= e.event_time
        ORDER BY a.changed_at, a.audit_id LIMIT
          1),
        l.direction) AS lane_direction,
       e.direction, e.result, e.reject_reason,
         (e.guard_user_id IS NOT NULL) AS
         is_override
FROM gate_events e
JOIN gate_lanes l ON l.lane_id = e.lane_id
JOIN gates g ON g.gate_id = l.gate_id;

CREATE VIEW v_an_alerts AS
SELECT alert_id, alert_type, created_at,
  resolved_at,
       TIMESTAMPDIFF(MINUTE, created_at,
         resolved_at) AS minutes_to_resolve
FROM alerts;

CREATE INDEX ix_sessions_entry_time ON
  parking_sessions (entry_time);
CREATE INDEX ix_sessions_exit_time ON
  parking_sessions (exit_time);
CREATE INDEX ix_events_event_time ON gate_events
  (event_time);
CREATE INDEX ix_audit_record_action_time ON
  audit_logs (table_name, record_id, action,
  changed_at, audit_id);
CREATE INDEX ix_sessions_type_entry ON
  parking_sessions (applied_person_type_id,
  entry_time);
