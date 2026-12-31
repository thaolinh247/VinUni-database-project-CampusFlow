-- =====================================================================
-- CampusFlow — MySQL roles and least-privilege grants (ERD v3.3)
-- Run LAST, after schema, seed, procedures, triggers and views:
--   mysql -u root campusflow < roles.sql
-- Run it again every time procedures.sql or views.sql is reloaded: those files drop and
-- recreate their routines / views, and MySQL drops the grants with them.
--
-- This file defines ROLES only and holds no password. The login accounts
-- (cf_guard, cf_owner, cf_admin, cf_analyst, cf_auth) are created by create_accounts.py
-- from passwords in a local .env file, and each gets exactly one role as its default.
--
--   r_guard    gate procedures, guest passes, alerts; masked guard views. No table access.
--   r_owner    own access codes and own data, through procedures only. No table or view.
--   r_admin    admin procedures; INSERT on the reference tables; UPDATE only on the columns
--              listed below (column grants); DELETE only on access_policies (FKs keep used
--              policies). SELECT on every table except app_users.password_hash.
--              Never writes vehicles, permits, sessions, codes, passes or the logs directly.
--   r_analyst  analytical views only.
--   r_auth     sp_auth_lookup only (login, before the role is known).
-- Internal procedures (sp_gate_*_core, sp_lock_vehicle_by_plate) and
-- the helper functions are granted to nobody: the public procedures and triggers run with
-- their definer's rights.
-- Triggers (triggers.sql) repeat the column rules, because root is not limited by grants.
-- =====================================================================

CREATE ROLE IF NOT EXISTS r_guard, r_owner, r_admin, r_analyst, r_auth;

-- start from nothing, so running the file again never leaves an old grant behind
REVOKE ALL PRIVILEGES, GRANT OPTION FROM r_guard, r_owner, r_admin, r_analyst, r_auth;

-- ---------------------------------------------------------------------
-- Guard
-- ---------------------------------------------------------------------
GRANT EXECUTE ON PROCEDURE campusflow.sp_entry                TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_exit                 TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_guard_override_entry TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_guard_override_exit  TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_issue_guest_pass     TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_cancel_guest_pass    TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_resolve_alert        TO r_guard;
GRANT SELECT ON campusflow.v_guard_open_sessions       TO r_guard;
GRANT SELECT ON campusflow.v_guard_recent_events       TO r_guard;
GRANT SELECT ON campusflow.v_guard_open_alerts         TO r_guard;
GRANT SELECT ON campusflow.v_guard_active_guest_passes TO r_guard;
GRANT SELECT ON campusflow.v_guard_lanes               TO r_guard;
GRANT SELECT ON campusflow.v_guard_vehicle_types       TO r_guard;
GRANT SELECT ON campusflow.v_guard_guest_types         TO r_guard;
GRANT SELECT ON campusflow.v_guard_parking_areas        TO r_guard;
GRANT SELECT ON campusflow.v_guard_parking_operations   TO r_guard;
GRANT SELECT ON campusflow.v_guard_contact_phones       TO r_guard;
GRANT SELECT ON campusflow.v_guard_parking_violations   TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_register_long_stay TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_set_parking_area TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_record_improper_parking TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_set_vehicle_policy TO r_guard;
GRANT EXECUTE ON PROCEDURE campusflow.sp_notify_parking_violation TO r_guard;

-- ---------------------------------------------------------------------
-- Owner
-- ---------------------------------------------------------------------
GRANT EXECUTE ON PROCEDURE campusflow.sp_create_access_code TO r_owner;
GRANT EXECUTE ON PROCEDURE campusflow.sp_revoke_access_code TO r_owner;
GRANT EXECUTE ON PROCEDURE campusflow.sp_owner_vehicles     TO r_owner;
GRANT EXECUTE ON PROCEDURE campusflow.sp_owner_history      TO r_owner;
GRANT EXECUTE ON PROCEDURE campusflow.sp_owner_codes        TO r_owner;

-- ---------------------------------------------------------------------
-- Admin
-- ---------------------------------------------------------------------
GRANT EXECUTE ON PROCEDURE campusflow.sp_issue_permit      TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_set_permit_status TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_register_vehicle  TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_assign_owner      TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_transfer_vehicle  TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_lift_blacklist    TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_resolve_alert     TO r_admin;

-- read: every table, but not the password hashes
GRANT SELECT ON campusflow.person_types     TO r_admin;
GRANT SELECT ON campusflow.persons          TO r_admin;
GRANT SELECT (user_id, person_id, username, role, is_active) ON campusflow.app_users TO r_admin;
GRANT SELECT ON campusflow.vehicle_types    TO r_admin;
GRANT SELECT ON campusflow.vehicles         TO r_admin;
GRANT SELECT ON campusflow.permits          TO r_admin;
GRANT SELECT ON campusflow.cards            TO r_admin;
GRANT SELECT ON campusflow.access_codes     TO r_admin;
GRANT SELECT ON campusflow.gates            TO r_admin;
GRANT SELECT ON campusflow.gate_lanes       TO r_admin;
GRANT SELECT ON campusflow.access_policies  TO r_admin;
GRANT SELECT ON campusflow.guest_passes     TO r_admin;
GRANT SELECT ON campusflow.blacklist        TO r_admin;
GRANT SELECT ON campusflow.parking_sessions TO r_admin;
GRANT SELECT ON campusflow.gate_events      TO r_admin;
GRANT SELECT ON campusflow.alerts           TO r_admin;
GRANT SELECT ON campusflow.audit_logs       TO r_admin;
GRANT SELECT ON campusflow.parking_areas TO r_admin;
GRANT SELECT ON campusflow.parking_registrations TO r_admin;
GRANT SELECT ON campusflow.parking_area_assignments TO r_admin;
GRANT SELECT ON campusflow.parking_violations TO r_admin;
GRANT UPDATE (relocated_at, relocation_cost_vnd) ON campusflow.parking_violations TO r_admin;
-- the dashboards' views
GRANT SELECT ON campusflow.v_guard_open_sessions TO r_admin;
GRANT SELECT ON campusflow.v_guard_open_alerts   TO r_admin;
GRANT SELECT ON campusflow.v_an_sessions         TO r_admin;
GRANT SELECT ON campusflow.v_an_events           TO r_admin;
GRANT SELECT ON campusflow.v_an_alerts           TO r_admin;

-- write: reference data. UPDATE only on the columns that may change; everything else
-- (a card's holder, a lane's gate, person type names, account role ...) is locked.
GRANT INSERT ON campusflow.persons TO r_admin;
GRANT UPDATE (person_type_id, full_name, email, phone_enc, status, dormitory_resident) ON campusflow.persons TO r_admin;
GRANT INSERT ON campusflow.app_users TO r_admin;
GRANT UPDATE (is_active, password_hash) ON campusflow.app_users TO r_admin;
GRANT INSERT ON campusflow.cards TO r_admin;
GRANT UPDATE (status) ON campusflow.cards TO r_admin;
GRANT INSERT ON campusflow.gates TO r_admin;
GRANT UPDATE (gate_name, status) ON campusflow.gates TO r_admin;
GRANT INSERT ON campusflow.gate_lanes TO r_admin;
GRANT UPDATE (lane_name, direction, status) ON campusflow.gate_lanes TO r_admin;
GRANT INSERT, DELETE ON campusflow.access_policies TO r_admin;
GRANT UPDATE (person_type_id, vehicle_type_id, gate_id, time_from, time_to, action, priority,
              max_dwell_minutes, status) ON campusflow.access_policies TO r_admin;
GRANT INSERT ON campusflow.vehicle_types TO r_admin;
GRANT UPDATE (name) ON campusflow.vehicle_types TO r_admin;
GRANT UPDATE (is_electric, campus_service, battery_type, required_charger_type) ON campusflow.vehicles TO r_admin;
GRANT EXECUTE ON PROCEDURE campusflow.sp_set_vehicle_policy TO r_admin;
GRANT INSERT ON campusflow.person_types TO r_admin;
-- a ban is added directly; it is lifted only through sp_lift_blacklist (no UPDATE / DELETE)
GRANT INSERT ON campusflow.blacklist TO r_admin;

-- ---------------------------------------------------------------------
-- Analyst
-- ---------------------------------------------------------------------
GRANT SELECT ON campusflow.v_an_sessions TO r_analyst;
GRANT SELECT ON campusflow.v_an_events   TO r_analyst;
GRANT SELECT ON campusflow.v_an_alerts   TO r_analyst;

-- ---------------------------------------------------------------------
-- Login
-- ---------------------------------------------------------------------
GRANT EXECUTE ON PROCEDURE campusflow.sp_auth_lookup TO r_auth;
