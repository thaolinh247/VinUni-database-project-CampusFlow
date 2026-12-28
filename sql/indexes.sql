-- CampusFlow: performance indexes for the report queries (see docs/benchmark/).
-- Run once after schema.sql and the data load. schema.sql drops them with the database.
USE campusflow;

-- Q1, Q3, Q4, Q5: sessions that entered in a date range
CREATE INDEX ix_sessions_entry_time ON parking_sessions (entry_time);

-- Q1: exits in a date range; Q6: sessions still open (exit_time IS NULL)
CREATE INDEX ix_sessions_exit_time ON parking_sessions (exit_time);

-- Q7: gate events in a date range
CREATE INDEX ix_events_event_time ON gate_events (event_time);

-- v_an_events resolves historical lane direction from the first later direction audit.
CREATE INDEX ix_audit_record_action_time ON audit_logs (table_name, record_id, action, changed_at, audit_id);

-- Takes over from the implicit FK index on applied_person_type_id (MySQL drops that one).
-- With the implicit index in place the optimizer drove Q1, Q3-Q5 from person_types
-- and never used ix_sessions_entry_time.
CREATE INDEX ix_sessions_type_entry ON parking_sessions (applied_person_type_id, entry_time);

ANALYZE TABLE parking_sessions, gate_events;
