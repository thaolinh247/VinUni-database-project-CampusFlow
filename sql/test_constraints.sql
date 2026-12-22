-- =====================================================================
-- CampusFlow — constraint smoke tests for schema.sql
-- Run after schema.sql + seed_minimal.sql on an empty database:
--   python3 run_tests.py test_constraints.sql
-- 82 statements. The 40 marked "-- EXPECT FAIL <errno> <name>: <description>" must raise exactly
-- that MySQL error, with <name> (the constraint, the column, or the quoted trigger message) in
-- its text; any other error is a failure. Every other statement must succeed.
-- Byte values below are dummy HMACs (UNHEX of fixed strings), not real data.
-- An "assert" is SELECT IF(cond, 'ok', (SELECT 1 UNION ALL SELECT 2)): it errors when cond is false.
-- =====================================================================
USE campusflow;

-- ---------- fixtures ----------
INSERT INTO persons (person_type_id, full_name, email) VALUES
  (1, 'Owner Lan',  'lan@test.local'),
  (1, 'Owner Minh', 'minh@test.local'),
  (3, 'Guard Nam',  'nam@test.local');
INSERT INTO app_users (person_id, username, password_hash, role) VALUES
  (3, 'nam.guard', 'x', 'GUARD'),
  (3, 'nam',       'x', 'OWNER');
INSERT INTO app_users (person_id, username, password_hash, role) VALUES
  (3, 'nam.guard2', 'x', 'GUARD');                                   -- EXPECT FAIL 1062 uq_app_users_person_role: 2nd GUARD account for one person

INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) VALUES
  (1, 1,    UNHEX(SHA2('plate-A',256)), 0x00, '30A-***45'),          -- vehicle 1, Lan
  (2, NULL, UNHEX(SHA2('plate-G',256)), 0x00, '29C-***88');          -- vehicle 2, guest
INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) VALUES
  (1, 2,    UNHEX(SHA2('plate-A',256)), 0x00, '30A-***45');          -- EXPECT FAIL 1062 uq_vehicles_active_plate: plate already ACTIVE

INSERT INTO permits (vehicle_id, valid_from) VALUES (1, '2026-09-01');                -- holder = owner (Lan)
INSERT INTO permits (vehicle_id, valid_from) VALUES (2, '2026-09-01');                -- EXPECT FAIL 1644 "permits: vehicle has no owner": permit for vehicle without owner
INSERT INTO cards (person_id, card_uid_hmac) VALUES (1, UNHEX(SHA2('card-1',256)));

-- ---------- permit overlap (vehicle 1, permit 1 starts 2026-09-01) ----------
UPDATE permits SET valid_until = '2027-01-01' WHERE permit_id = 1;
INSERT INTO permits (vehicle_id, valid_from, valid_until) VALUES (1, '2026-12-01', '2027-06-01');  -- EXPECT FAIL 1644 "permits: overlaps another non-revoked permit of this vehicle": overlaps permit 1
INSERT INTO permits (vehicle_id, valid_from, valid_until) VALUES (1, '2027-01-01', '2027-12-31');  -- renewal starting where permit 1 ends: allowed
SET @renewal = LAST_INSERT_ID();
UPDATE permits SET valid_from = '2026-12-15' WHERE permit_id = @renewal;                           -- EXPECT FAIL 1644 "permits: overlaps another non-revoked permit of this vehicle": update makes it overlap
UPDATE permits SET status = 'SUSPENDED' WHERE permit_id = @renewal;
INSERT INTO permits (vehicle_id, valid_from, valid_until) VALUES (1, '2027-03-01', '2027-04-01');  -- EXPECT FAIL 1644 "permits: overlaps another non-revoked permit of this vehicle": overlaps a SUSPENDED permit
UPDATE permits SET status = 'REVOKED' WHERE permit_id = @renewal;
INSERT INTO permits (vehicle_id, valid_from) VALUES (1, '2027-01-01');                             -- re-issue after revoke: allowed
UPDATE permits SET status = 'ACTIVE' WHERE permit_id = @renewal;                                   -- EXPECT FAIL 1644 "permits: overlaps another non-revoked permit of this vehicle": reactivating would overlap

-- ---------- access codes ----------
INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at)
  VALUES (1, 'ENTRY', UNHEX(SHA2('code-1',256)), '2026-12-19 08:00', '2026-12-19 09:00');
INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at)
  VALUES (1, 'EXIT',  UNHEX(SHA2('code-2',256)), '2026-12-19 08:10', '2026-12-19 09:10');  -- EXPECT FAIL 1062 uq_access_codes_one_valid: 2nd valid code
UPDATE access_codes SET failed_attempts = 6 WHERE code_id = 1;                                 -- EXPECT FAIL 3819 ck_access_codes_attempts: > 5 attempts

-- ---------- sessions ----------
-- Lan enters with code 1 at Main gate IN-1 (lane 1)
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, permit_id, entry_code_id, entry_lane_id, entry_time)
  VALUES (1, 1, 1, 1, 1, '2026-12-19 08:05');
UPDATE access_codes SET used_at = '2026-12-19 08:05' WHERE code_id = 1;
INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at)
  VALUES (2, 'ENTRY', UNHEX(SHA2('code-3',256)), '2026-12-19 08:10', '2026-12-19 09:10');     -- EXPECT FAIL 1644 "access_codes: vehicle has no owner": code for vehicle without owner
-- millisecond precision: an EXIT code made 0.4 s after entry must compare as later
INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at)
  VALUES (1, 'EXIT', UNHEX(SHA2('code-ms',256)), '2026-12-19 08:05:00.400', '2026-12-19 09:05:00.400');
SET @exit_code = LAST_INSERT_ID();
SELECT IF((SELECT c.created_at >= s.entry_time AND c.created_at = '2026-12-19 08:05:00.400'
           FROM access_codes c, parking_sessions s WHERE c.code_id = @exit_code AND s.session_id = 1),
          'ok', (SELECT 1 UNION ALL SELECT 2));                                                -- assert: milliseconds kept
UPDATE parking_sessions SET exit_code_id = @exit_code WHERE session_id = 1;                    -- EXPECT FAIL 3819 ck_sessions_exit_code_closed: exit code on an open session
UPDATE parking_sessions SET exit_code_id = 1, exit_time = '2026-12-19 09:00', exit_lane_id = 2 WHERE session_id = 1;  -- EXPECT FAIL 3819 ck_sessions_distinct_codes: same code for entry and exit
UPDATE access_codes SET revoked_at = '2026-12-19 08:06' WHERE code_id = 1;                    -- EXPECT FAIL 3819 ck_access_codes_used_xor_revoked: used and revoked
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, permit_id, entry_card_id, entry_lane_id, entry_time)
  VALUES (1, 1, 1, 1, 1, '2026-12-19 08:30');                                                     -- EXPECT FAIL 1062 uq_sessions_one_open: 2nd open session
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, entry_card_id, entry_lane_id, entry_time)
  VALUES (2, 1, 1, 1, '2026-12-19 08:30');                                                        -- EXPECT FAIL 3819 ck_sessions_one_authorization: no permit and no pass
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, permit_id, entry_lane_id, entry_time)
  VALUES (2, 1, 1, 1, '2026-12-19 08:30');                                                        -- EXPECT FAIL 1452 fk_sessions_permit: permit of another vehicle

-- guest pass for the guest vehicle
INSERT INTO guest_passes (vehicle_id, person_type_id, issued_by, visitor_name, issued_at, valid_until)
  VALUES (2, 4, 1, 'Visitor X', '2026-12-19 09:00', '2026-12-19 12:00');
INSERT INTO guest_passes (vehicle_id, person_type_id, issued_by, visitor_name, issued_at, valid_until)
  VALUES (2, 4, 1, 'Visitor Y', '2026-12-19 09:00', '2026-12-19 08:00');                     -- EXPECT FAIL 3819 ck_guest_passes_window: expires before issue
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, guest_pass_id, entry_lane_id, entry_time)
  VALUES (2, 4, 1, 3, '2026-12-19 09:05');
SET @guest_session = LAST_INSERT_ID();   -- failed INSERTs consume AUTO_INCREMENT values, so never hard-code ids
UPDATE parking_sessions SET exit_time = '2026-12-19 10:00', exit_lane_id = 2 WHERE session_id = @guest_session;  -- cross-gate exit
INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, guest_pass_id, entry_lane_id, entry_time)
  VALUES (2, 4, 1, 1, '2026-12-19 11:00');                                                        -- EXPECT FAIL 1062 uq_sessions_guest_pass: pass already used
UPDATE parking_sessions SET exit_time = '2026-12-19 07:00', exit_lane_id = 2 WHERE session_id = 1;  -- EXPECT FAIL 3819 ck_sessions_times: exit before entry
UPDATE parking_sessions SET exit_time = '2026-12-19 10:00' WHERE session_id = 1;                    -- EXPECT FAIL 3819 ck_sessions_exit_pair: exit_time without exit lane

-- ---------- gate events and alerts ----------
INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, code_id, direction, result, event_time)
  VALUES ('req-0', 1, 1, 1, 1, 'IN', 'ACCEPTED', '2026-12-19 08:05');                         -- EXPECT FAIL 3819 ck_events_code_presented: code_id without presented_code_id
INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, code_id, presented_code_id, direction, result, event_time)
  VALUES ('req-1', 1, 1, 1, 1, 1, 'IN', 'ACCEPTED', '2026-12-19 08:05');
SET @ev_lan_entry = LAST_INSERT_ID();
INSERT INTO gate_events (request_id, lane_id, vehicle_id, direction, result, event_time)
  VALUES ('req-1', 1, 1, 'IN', 'ACCEPTED', '2026-12-19 08:05');                               -- EXPECT FAIL 1062 uq_gate_events_request: duplicate request_id
INSERT INTO gate_events (request_id, lane_id, vehicle_id, direction, result, event_time)
  VALUES ('req-2', 2, 1, 'IN', 'REJECTED', '2026-12-19 08:06');                               -- EXPECT FAIL 3819 ck_events_reject: rejected without reason
INSERT INTO gate_events (request_id, lane_id, vehicle_id, guest_pass_id, direction, result, reject_reason, event_time)
  VALUES ('req-3', 3, 2, 1, 'IN', 'REJECTED', 'PASS_INVALID', '2026-12-19 11:00');       -- rejected guest pass is logged
INSERT INTO gate_events (request_id, lane_id, vehicle_id, guard_user_id, direction, result, event_time)
  VALUES ('req-4', 1, 1, 1, 'IN', 'ACCEPTED', '2026-12-19 08:07');                            -- EXPECT FAIL 3819 ck_events_override: override without reason

INSERT INTO alerts (session_id, alert_type) VALUES (1, 'OVERSTAY');
INSERT INTO alerts (session_id, alert_type) VALUES (1, 'OVERSTAY');                            -- EXPECT FAIL 1062 uq_alerts_once_per_session: once per session
INSERT INTO alerts (session_id, alert_type) VALUES (1, 'MANUAL_OVERRIDE');
INSERT INTO alerts (session_id, alert_type) VALUES (1, 'MANUAL_OVERRIDE');                     -- allowed twice
INSERT INTO alerts (alert_type) VALUES ('EXIT_WITHOUT_SESSION');                               -- EXPECT FAIL 3819 ck_alerts_source: no session and no event
UPDATE alerts SET resolved_at = NOW(3) WHERE alert_id = 1;                                     -- EXPECT FAIL 3819 ck_alerts_resolved: resolved without resolver

-- event consistency (vehicle 1 = Lan, vehicle 2 = guest)
INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, direction, result, reject_reason, event_time)
  VALUES ('req-5', 2, 2, 1, 'OUT', 'REJECTED', 'TEST', '2026-12-19 12:00');                    -- EXPECT FAIL 1452 fk_events_session: session of another vehicle
INSERT INTO gate_events (request_id, lane_id, vehicle_id, code_id, presented_code_id, direction, result, reject_reason, event_time)
  VALUES ('req-6', 1, 2, 1, 1, 'IN', 'REJECTED', 'TEST', '2026-12-19 12:00');                     -- EXPECT FAIL 1452 fk_events_code: code of another vehicle
INSERT INTO gate_events (request_id, lane_id, session_id, direction, result, reject_reason, event_time)
  VALUES ('req-7', 2, 1, 'OUT', 'REJECTED', 'TEST', '2026-12-19 12:00');                       -- EXPECT FAIL 3819 ck_events_vehicle_known: session without vehicle
INSERT INTO gate_events (request_id, lane_id, vehicle_id, presented_code_id, direction, result, reject_reason, event_time)
  VALUES ('req-8', 1, 2, 1, 'IN', 'REJECTED', 'CODE_MISMATCH', '2026-12-19 12:00');            -- mismatch: presented code kept, code_id NULL
INSERT INTO gate_events (request_id, lane_id, vehicle_id, code_id, presented_code_id, direction, result, reject_reason, event_time)
  VALUES ('req-9', 1, 1, 1, 2, 'IN', 'REJECTED', 'TEST', '2026-12-19 12:00');                  -- EXPECT FAIL 3819 ck_events_code_presented: code_id differs from presented code
INSERT INTO alerts (session_id, event_id, alert_type) VALUES (@guest_session, @ev_lan_entry, 'DUPLICATE_ENTRY'); -- EXPECT FAIL 1452 fk_alerts_event_session: event of another session
INSERT INTO alerts (session_id, event_id, alert_type) VALUES (1, @ev_lan_entry, 'DUPLICATE_ENTRY');

-- one accepted IN / OUT per session
INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, direction, result, reject_reason, event_time)
  VALUES ('req-10', 3, 1, 1, 'IN', 'REJECTED', 'DUPLICATE_ENTRY', '2026-12-19 08:30');         -- rejected event for the session: allowed
INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, card_id, direction, result, event_time)
  VALUES ('req-11', 3, 1, 1, 1, 'IN', 'ACCEPTED', '2026-12-19 08:31');                         -- EXPECT FAIL 1062 uq_gate_events_accepted_once: 2nd accepted IN for one session

-- dwell snapshot
UPDATE parking_sessions SET applied_max_dwell_minutes = 30 WHERE session_id = 1;              -- EXPECT FAIL 3819 ck_sessions_dwell: snapshot without policy
UPDATE parking_sessions SET policy_id = 3, applied_max_dwell_minutes = 30 WHERE session_id = 1;

-- ---------- policies ----------
INSERT INTO parking_sessions (vehicle_id, permit_id, entry_lane_id, entry_time)
  VALUES (1, 1, 1, '2026-12-19 18:00');                                                        -- EXPECT FAIL 1364 applied_person_type_id: session without person type
UPDATE access_policies SET max_dwell_minutes = 60 WHERE policy_id = 3;                         -- EXPECT FAIL 1644 "access_policies: used by sessions": policy 3 is used by session 1
UPDATE access_policies SET status = 'INACTIVE' WHERE policy_id = 3;                            -- deactivating a used policy: allowed
UPDATE access_policies SET priority = 25 WHERE policy_id = 2;                                  -- unused policy may still be edited
INSERT INTO access_policies (time_from, action, priority) VALUES ('08:00', 'DENY', 1);         -- EXPECT FAIL 3819 ck_policies_window_pair: half window
INSERT INTO access_policies (action, priority, max_dwell_minutes) VALUES ('DENY', 1, 30);      -- EXPECT FAIL 3819 ck_policies_dwell: dwell on DENY

-- ---------- vehicle sale: retire old row, new row for Minh ----------
UPDATE vehicles SET owner_person_id = 2 WHERE vehicle_id = 1;                                  -- EXPECT FAIL 1644 "vehicles: owner cannot change": a vehicle row never changes owner
UPDATE parking_sessions SET exit_time = '2026-12-19 17:00', exit_lane_id = 4 WHERE session_id = 1;
UPDATE permits SET status = 'REVOKED' WHERE permit_id = 1;
UPDATE vehicles SET status = 'RETIRED' WHERE vehicle_id = 1;
INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked)
  VALUES (1, 2, UNHEX(SHA2('plate-A',256)), 0x00, '30A-***45');                               -- now allowed
SET @minh_vehicle = LAST_INSERT_ID();
INSERT INTO permits (vehicle_id, valid_from) VALUES (@minh_vehicle, '2026-12-20');             -- holder = Minh
UPDATE vehicles SET owner_person_id = 1 WHERE vehicle_id = 2;                                  -- guest vehicle gets an owner: allowed
UPDATE vehicles SET owner_person_id = 2 WHERE vehicle_id = 2;                                  -- EXPECT FAIL 1644 "vehicles: owner cannot change": once owned, owner is fixed

-- ---------- summary ----------
SELECT 'sessions' AS t, COUNT(*) AS n FROM parking_sessions
UNION ALL SELECT 'vehicles', COUNT(*) FROM vehicles
UNION ALL SELECT 'events', COUNT(*) FROM gate_events
UNION ALL SELECT 'alerts', COUNT(*) FROM alerts;
-- expected: sessions 2, vehicles 3, events 4, alerts 4
