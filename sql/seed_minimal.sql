-- =====================================================================
-- CampusFlow — minimal reference data (lookups, gates, lanes, policies)
-- Run after schema.sql. Synthetic people / vehicles / events come from
-- the data generator (Analytics & Performance), not from this file.
-- Gate names and policy times are ASSUMED until confirmed with campus security.
-- =====================================================================
USE campusflow;

INSERT INTO person_types (name) VALUES
  ('STUDENT'), ('TRAINEE'), ('FACULTY_STAFF'), ('VISITOR'), ('DELIVERY');

INSERT INTO vehicle_types (name) VALUES
  ('MOTORCYCLE'), ('CAR');

INSERT INTO gates (gate_name) VALUES
  ('Main gate'), ('Side gate');

INSERT INTO gate_lanes (gate_id, lane_name, direction)
SELECT g.gate_id, l.lane_name, l.direction
FROM gates g
JOIN (SELECT 'IN-1' AS lane_name, 'IN' AS direction
      UNION ALL SELECT 'OUT-1', 'OUT') l
ORDER BY g.gate_id, l.direction;

-- P1: side gate closed 22:00-06:00 for everyone
INSERT INTO access_policies (person_type_id, vehicle_type_id, gate_id, time_from, time_to, action, priority, max_dwell_minutes)
SELECT NULL, NULL, gate_id, '22:00:00', '06:00:00', 'DENY', 30, NULL
FROM gates WHERE gate_name = 'Side gate';

-- P2: no visitors 22:00-06:00
INSERT INTO access_policies (person_type_id, vehicle_type_id, gate_id, time_from, time_to, action, priority, max_dwell_minutes)
SELECT person_type_id, NULL, NULL, '22:00:00', '06:00:00', 'DENY', 20, NULL
FROM person_types WHERE name = 'VISITOR';

-- P3: delivery allowed all day, at most 30 minutes on campus
INSERT INTO access_policies (person_type_id, vehicle_type_id, gate_id, time_from, time_to, action, priority, max_dwell_minutes)
SELECT person_type_id, NULL, NULL, NULL, NULL, 'ALLOW', 10, 30
FROM person_types WHERE name = 'DELIVERY';
