"""Least privilege, tested with the real login accounts (roles.sql + create_accounts.py).

The five accounts are created for the run with random passwords and dropped at the end.
Because that replaces any existing cf_* accounts on the server, the test refuses to start
when one exists, unless CF_TEST_ACCOUNTS=recreate (run_all_tests.sh sets it).

  1. exact grant lists: each role holds exactly the routines and table / view privileges
     the security plan allows (catches a grant added by mistake)
  2. each account can do its job (positive checks)
  3. each account is refused everything else with a privilege error
     (1142 table, 1143 column, 1370 routine, 1227 server privilege)
  4. login lookup (sp_auth_lookup) through cf_auth

Run on a fresh database (schema, seed, procedures, triggers, views, roles):
  CF_TEST_ACCOUNTS=recreate python3 test_permissions.py
"""
import os
import secrets
import warnings
from sec_testlib import *
from create_accounts import ACCOUNTS, create_accounts, drop_accounts

warnings.filterwarnings("ignore", category=DeprecationWarning)   # cursor.stored_results()
suite = Suite()
test = suite.test
PW = {login: secrets.token_urlsafe(24) for login in ACCOUNTS}
DENIED = (1142, 1143, 1370, 1227)


def login(name):
    c = config.connect(name, PW[name])
    set_now(c, DAY)
    return c


def denied(c, sql, args=(), codes=DENIED):
    try:
        cur = c.cursor()
        cur.execute(sql, args)
        if cur.with_rows:
            cur.fetchall()
        cur.close()
    except mysql.connector.Error as e:
        c.rollback()
        check(e.errno in codes, f'{sql!r}: expected a privilege error, got {e.errno} {e.msg}')
        return e.errno
    raise Fail(f'{sql!r} was allowed')


def as_actor(c, user_id, sql, args=()):
    set_actor(c, user_id)
    try:
        cur = c.cursor()
        cur.execute(sql, args)
        rows = cur.fetchall() if cur.with_rows else []
        cur.close()
        c.commit()
        return rows
    finally:
        set_actor(c, None)


def proc_rows(c, user_id, proc, *args):
    set_actor(c, user_id)
    try:
        cur = c.cursor()
        res = cur.callproc(proc, args)
        rows = [r for rs in cur.stored_results() for r in rs.fetchall()]
        cur.close()
        c.commit()
        return res, rows
    finally:
        set_actor(c, None)


# ---------------------------------------------------------------- 1. exact grants

EXPECTED_ROUTINES = {
    'r_guard': {'sp_entry', 'sp_exit', 'sp_guard_override_entry', 'sp_guard_override_exit',
                'sp_issue_guest_pass', 'sp_cancel_guest_pass', 'sp_resolve_alert', 'sp_register_long_stay', 'sp_set_parking_area',
                'sp_record_improper_parking', 'sp_set_vehicle_policy', 'sp_notify_parking_violation'},
    'r_owner': {'sp_create_access_code', 'sp_revoke_access_code', 'sp_owner_vehicles',
                'sp_owner_history', 'sp_owner_codes'},
    'r_admin': {'sp_issue_permit', 'sp_set_permit_status', 'sp_register_vehicle', 'sp_assign_owner',
                'sp_transfer_vehicle', 'sp_lift_blacklist', 'sp_resolve_alert', 'sp_set_vehicle_policy'},
    'r_analyst': set(),
    'r_auth': {'sp_auth_lookup'},
}
ADMIN_TABLE_PRIVS = {   # table -> (table-level privileges, columns with UPDATE)
    'person_types': ({'Select', 'Insert'}, set()),
    'persons': ({'Select', 'Insert'}, {'person_type_id', 'full_name', 'email', 'phone_enc', 'status',
                                      'dormitory_resident'}),
    'app_users': ({'Insert'}, {'is_active', 'password_hash'}),
    'vehicle_types': ({'Select', 'Insert'}, {'name'}),
    'vehicles': ({'Select'}, {'is_electric', 'campus_service', 'battery_type', 'required_charger_type'}),
    'parking_areas': ({'Select'}, set()), 'parking_registrations': ({'Select'}, set()),
    'parking_area_assignments': ({'Select'}, set()),
    'parking_violations': ({'Select'}, {'relocated_at', 'relocation_cost_vnd'}),
    'permits': ({'Select'}, set()),
    'cards': ({'Select', 'Insert'}, {'status'}),
    'access_codes': ({'Select'}, set()),
    'gates': ({'Select', 'Insert'}, {'gate_name', 'status'}),
    'gate_lanes': ({'Select', 'Insert'}, {'lane_name', 'direction', 'status'}),
    'access_policies': ({'Select', 'Insert', 'Delete'},
                        {'person_type_id', 'vehicle_type_id', 'gate_id', 'time_from', 'time_to', 'action',
                         'priority', 'max_dwell_minutes', 'status'}),
    'guest_passes': ({'Select'}, set()), 'blacklist': ({'Select', 'Insert'}, set()),
    'parking_sessions': ({'Select'}, set()), 'gate_events': ({'Select'}, set()),
    'alerts': ({'Select'}, set()), 'audit_logs': ({'Select'}, set()),
    'v_guard_open_sessions': ({'Select'}, set()), 'v_guard_open_alerts': ({'Select'}, set()),
    'v_an_sessions': ({'Select'}, set()), 'v_an_events': ({'Select'}, set()), 'v_an_alerts': ({'Select'}, set()),
}


@test('G1 each role holds exactly the routines it should (internal procedures: nobody)')
def _(c):
    for role, want in EXPECTED_ROUTINES.items():
        got = {r[0] for r in q(c, "SELECT Routine_name FROM mysql.procs_priv WHERE User = %s AND Db = 'campusflow'",
                               (role,))}
        eq(got, want, role)
    internal = q1(c, "SELECT COUNT(*) FROM mysql.procs_priv WHERE Routine_name IN "
                     "('sp_gate_entry_core','sp_gate_exit_core','sp_lock_vehicle_by_plate',"
                     " 'sp_record_overstay','sp_job_parking_violations',"
                     " 'fn_user_has_role','fn_is_app_actor','fn_audit_actor')")
    eq(internal, 0, 'grants on internal routines')


@test('G2 table / view privileges: guard, owner, analyst, auth only views; admin exactly as planned')
def _(c):
    rows = q(c, "SELECT User, Table_name, Table_priv, Column_priv FROM mysql.tables_priv WHERE Db = 'campusflow' "
                "AND User LIKE 'r\\_%'")
    by_role = {}
    for user_, table, tp, cp in rows:
        by_role.setdefault(user_, {})[table] = (set(tp) if tp else set(), set(cp) if cp else set())
    eq({t for t in by_role.get('r_guard', {})}, {'v_guard_open_sessions', 'v_guard_recent_events',
       'v_guard_open_alerts', 'v_guard_active_guest_passes', 'v_guard_lanes', 'v_guard_vehicle_types',
       'v_guard_guest_types', 'v_guard_parking_areas', 'v_guard_parking_operations',
       'v_guard_contact_phones', 'v_guard_parking_violations'}, 'guard objects')
    check(all(tp == {'Select'} for tp, _cp in by_role['r_guard'].values()), 'guard: SELECT only')
    eq(by_role.get('r_owner', {}), {}, 'owner has no table or view')
    eq(set(by_role.get('r_analyst', {})), {'v_an_sessions', 'v_an_events', 'v_an_alerts'}, 'analyst objects')
    eq(by_role.get('r_auth', {}), {}, 'auth has no table or view')
    admin_ = by_role['r_admin']
    eq(set(admin_), set(ADMIN_TABLE_PRIVS), 'admin tables')
    for table, (want_tp, want_upd) in ADMIN_TABLE_PRIVS.items():
        eq(admin_[table][0], want_tp, f'admin table privileges on {table}')
        upd = {r[0] for r in q(c, "SELECT Column_name FROM mysql.columns_priv WHERE User = 'r_admin' "
                                  "AND Table_name = %s AND FIND_IN_SET('Update', Column_priv)", (table,))}
        eq(upd, want_upd, f'admin UPDATE columns on {table}')
    sel = {r[0] for r in q(c, "SELECT Column_name FROM mysql.columns_priv WHERE User = 'r_admin' "
                              "AND Table_name = 'app_users' AND FIND_IN_SET('Select', Column_priv)")}
    eq(sel, {'user_id', 'person_id', 'username', 'role', 'is_active'}, 'admin SELECT columns on app_users')
    eq(q1(c, "SELECT COUNT(*) FROM mysql.db WHERE User LIKE 'r\\_%'"), 0, 'no database-wide grants')
    eq(q1(c, "SELECT COUNT(*) FROM mysql.user WHERE User LIKE 'r\\_%' AND (Super_priv='Y' OR Create_user_priv='Y' "
             "OR File_priv='Y' OR Process_priv='Y')"), 0, 'no server privileges')


@test('G3 procedures run as cf_definer, not root: locked account, no more table rights than planned')
def _(c):
    owners = q(c, "SELECT routine_name, definer FROM information_schema.routines "
                  "WHERE routine_schema = 'campusflow' AND routine_name <> 'fn_audit_actor'")
    check(len(owners) >= 25, f'only {len(owners)} routines')
    eq([r for r in owners if r[1] != 'cf_definer@localhost'], [], 'routines with another definer')
    try:
        config.connect('cf_definer').close()
        raise Fail('login as cf_definer was allowed')
    except mysql.connector.Error as e:
        eq(e.errno, 3118, 'account locked')
    got = {t: set(p) for t, p in q(c, "SELECT Table_name, Table_priv FROM mysql.tables_priv "
                                      "WHERE User = 'cf_definer' AND Db = 'campusflow'")}
    read, write = {'Select'}, {'Select', 'Insert', 'Update'}
    want = {**dict.fromkeys(('person_types', 'persons', 'app_users', 'vehicle_types', 'cards', 'gates',
                             'gate_lanes', 'access_policies'), read),
            **dict.fromkeys(('vehicles', 'permits', 'access_codes', 'guest_passes', 'parking_sessions',
                             'alerts'), write),
            'blacklist': {'Select', 'Update', 'Delete'}, 'gate_events': {'Select', 'Insert'},
            'audit_logs': {'Insert'}}
    # parking policy: its triggers run as cf_definer, so it needs TRIGGER on the tables they are on
    want.update({'parking_areas': read, 'parking_registrations': write | {'Trigger'},
                 'parking_violations': write | {'Trigger'},
                 'parking_area_assignments': {'Select', 'Insert', 'Trigger'}})
    for t in ('persons', 'vehicles', 'parking_sessions'):
        want[t] = want[t] | {'Trigger'}
    eq(got, want, 'table rights')
    eq(q1(c, "SELECT GROUP_CONCAT(privilege_type) FROM information_schema.user_privileges "
             "WHERE grantee = %s", ("'cf_definer'@'localhost'",)), 'USAGE', 'server privileges')


# ---------------------------------------------------------------- 2/3. guard

@test('R1 guard: gate procedures, guest pass, views — and nothing else')
def _(c):
    g = guard(c)
    r = registered(c)
    k = login('cf_guard')
    try:
        res = k.cursor().callproc('sp_entry', (uid('req'), MAIN_IN, r.plate, r.card, None, None, None, None))
        k.commit()
        eq(res[5], 'ACCEPTED', 'sp_entry')
        res, _rows = proc_rows(k, g, 'sp_issue_guest_pass', g, H(uid('plate')), b'\x00', '00G-***00', CAR,
                               VISITOR, 'V', None, '2026-12-21 18:00:00', None, None)
        check(res[9], 'guest pass issued')
        check(len(as_actor(k, None, "SELECT * FROM v_guard_open_sessions")) >= 1, 'open sessions view')
        as_actor(k, None, "SELECT * FROM v_guard_lanes")
        for sql in ("SELECT * FROM persons", "SELECT plate_enc FROM vehicles", "SELECT * FROM gate_events",
                    "SELECT * FROM v_an_sessions", "INSERT INTO gates (gate_name) VALUES ('x')",
                    "UPDATE gate_lanes SET status = 'INACTIVE'", "DELETE FROM alerts",
                    "CALL sp_issue_permit(1, 1, NULL, NULL, @p)", "CALL sp_register_vehicle(1,1,1,NULL,NULL,NULL,@v)",
                    "CALL sp_gate_entry_core('x', 1, NULL, NULL, NULL, NULL, NULL, @a, @b, @c)",
                    "CALL sp_owner_vehicles(1)", "CALL sp_auth_lookup('x')"):
            denied(k, sql)
    finally:
        k.close()


@test('R2 owner: own procedures only; no table, no view, no gate procedure')
def _(c):
    r = registered(c)
    k = login('cf_owner')
    try:
        _res, rows = proc_rows(k, r.user, 'sp_owner_vehicles', r.user)
        eq([row[0] for row in rows], [r.vehicle], 'own vehicle listed')
        res, _ = proc_rows(k, r.user, 'sp_create_access_code', r.user, r.vehicle, 'ENTRY', H(uid('c')), None, None)
        check(res[4], 'code created')
        for sql in ("SELECT * FROM vehicles", "SELECT * FROM access_codes", "SELECT * FROM v_guard_open_sessions",
                    "SELECT * FROM v_an_sessions", "CALL sp_entry('x', 1, NULL, NULL, NULL, @a, @b, @c)",
                    "CALL sp_issue_guest_pass(1,NULL,NULL,NULL,1,4,'v',NULL,NULL,@a,@b)",
                    "UPDATE access_codes SET revoked_at = NULL"):
            denied(k, sql)
    finally:
        k.close()


@test('R3 admin: reference data and admin procedures work with an actor')
def _(c):
    adm = admin(c)
    r = registered(c)
    k = login('cf_admin')
    try:
        as_actor(k, adm, "INSERT INTO gates (gate_name) VALUES (%s)", (uid('gate'),))
        as_actor(k, adm, "UPDATE cards SET status = 'SUSPENDED' WHERE card_id = %s", (r.card_id,))
        as_actor(k, adm, "UPDATE app_users SET is_active = FALSE WHERE user_id = %s", (r.user,))
        as_actor(k, adm, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s, 'test')", (r.vehicle,))
        bid = q1(c, "SELECT MAX(blacklist_id) FROM blacklist WHERE vehicle_id = %s", (r.vehicle,))
        res, _ = proc_rows(k, adm, 'sp_lift_blacklist', adm, bid, None)
        eq(res[2], 'DELETED', 'lift ban')
        res, _ = proc_rows(k, adm, 'sp_register_vehicle', adm, person(c), CAR, H(uid('p')), b'x', 'm', None)
        check(res[6], 'vehicle registered')
        as_actor(k, adm, "INSERT INTO access_policies (action, priority) VALUES ('DENY', 1)")
        pid = q1(c, "SELECT MAX(policy_id) FROM access_policies")
        as_actor(k, adm, "DELETE FROM access_policies WHERE policy_id = %s", (pid,))
        eq(len(as_actor(k, None, "SELECT user_id, username, role, is_active FROM app_users WHERE user_id = %s",
                        (adm,))), 1, 'reads accounts without hashes')
        eq(q1(c, "SELECT COUNT(*) FROM audit_logs WHERE changed_by = %s", (adm,)) >= 6, True, 'all audited as admin')
    finally:
        k.close()


@test('R4 admin is refused: password hashes, locked columns, direct writes on vehicles / permits / logs')
def _(c):
    k = login('cf_admin')
    try:
        for sql in ("SELECT password_hash FROM app_users", "SELECT * FROM app_users",
                    "UPDATE cards SET person_id = 1", "UPDATE cards SET card_uid_hmac = NULL",
                    "UPDATE app_users SET role = 'ADMIN'", "UPDATE app_users SET username = 'x'",
                    "UPDATE gate_lanes SET gate_id = 2",
                    "UPDATE person_types SET name = 'GUEST'", "UPDATE blacklist SET valid_until = NULL",
                    "DELETE FROM blacklist", "DELETE FROM persons", "DELETE FROM cards", "DELETE FROM app_users",
                    "INSERT INTO vehicles (vehicle_type_id, plate_hmac, plate_enc, plate_masked) VALUES (1, 0x00, 0x00, 'm')",
                    "UPDATE vehicles SET status = 'RETIRED'", "INSERT INTO permits (vehicle_id, valid_from) VALUES (1, NOW())",
                    "UPDATE permits SET status = 'ACTIVE'", "UPDATE parking_sessions SET exit_time = NOW()",
                    "UPDATE access_codes SET revoked_at = NULL", "UPDATE gate_events SET result = 'ACCEPTED'",
                    "DELETE FROM audit_logs", "TRUNCATE TABLE gate_events", "DROP TABLE audit_logs",
                    "DROP TRIGGER trg_audit_logs_no_delete", "ALTER TABLE gate_events ADD COLUMN x INT",
                    "CALL sp_entry('x', 1, NULL, NULL, NULL, @a, @b, @c)",
                    "CALL sp_gate_exit_core('x', 1, NULL, NULL, NULL, NULL, NULL, @a, @b, @c)",
                    "CALL sp_create_access_code(1, 1, 'ENTRY', NULL, @a, @b)", "CALL sp_auth_lookup('x')",
                    "CREATE USER 'evil'@'%' IDENTIFIED BY 'x'", "GRANT r_admin TO 'cf_guard'@'localhost'"):
            denied(k, sql)
    finally:
        k.close()


@test('R5 analyst: analytical views only')
def _(c):
    k = login('cf_analyst')
    try:
        cur = k.cursor(); cur.execute("SELECT * FROM v_an_sessions LIMIT 5"); cur.fetchall()
        cols = [d[0] for d in cur.description]; cur.close()
        for bad in ('vehicle_id', 'plate_masked', 'plate_hmac', 'person_id', 'full_name', 'email'):
            check(bad not in cols, f'v_an_sessions exposes {bad}')
        for sql in ("SELECT * FROM parking_sessions", "SELECT * FROM persons", "SELECT * FROM v_guard_open_sessions",
                    "CALL sp_auth_lookup('x')", "CALL sp_owner_history(1, NULL, NULL)",
                    "INSERT INTO gates (gate_name) VALUES ('x')"):
            denied(k, sql)
    finally:
        k.close()


# ---------------------------------------------------------------- 4. login

def lookup(k, username):
    cur = k.cursor()
    cur.callproc('sp_auth_lookup', (username,))
    rows = [r for rs in cur.stored_results() for r in rs.fetchall()]
    cur.close()
    k.commit()
    return rows


@test('L1 login lookup: active account -> (user_id, role, hash); the cf_auth account can do nothing else')
def _(c):
    p = person(c)
    name = uid('login')
    u = ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,'$2b$12$abc','OWNER')",
           (p, name))
    k = login('cf_auth')
    try:
        eq(lookup(k, name), [(u, 'OWNER', '$2b$12$abc')], 'lookup')
        for sql in ("SELECT * FROM app_users", "SELECT * FROM v_guard_lanes", "CALL sp_owner_vehicles(1)",
                    "CALL sp_entry('x', 1, NULL, NULL, NULL, @a, @b, @c)"):
            denied(k, sql)
    finally:
        k.close()


@test('L2 login lookup returns nothing (same as unknown) for: inactive account, INACTIVE person, system actor')
def _(c):
    off_name, gone_name = uid('login'), uid('login')
    off = ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,'h','OWNER')",
             (person(c), off_name))
    ex(c, "UPDATE app_users SET is_active = FALSE WHERE user_id = %s", (off,))
    ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,'h','OWNER')",
       (person(c, status='INACTIVE'), gone_name))
    k = login('cf_auth')
    try:
        for name in (off_name, gone_name, 'system', 'no-such-user-' + uid('x')):
            eq(lookup(k, name), [], f'lookup {name}')
    finally:
        k.close()


def main():
    root = connect()
    existing = q(root, "SELECT User FROM mysql.user WHERE User IN (%s)" % ','.join(['%s'] * len(ACCOUNTS)),
                 tuple(ACCOUNTS))
    if existing and os.environ.get('CF_TEST_ACCOUNTS') != 'recreate':
        raise SystemExit('cf_* accounts already exist on this server (%s); this test would replace them. '
                         'Set CF_TEST_ACCOUNTS=recreate to allow it.' % ', '.join(r[0] for r in existing))
    create_accounts(root, PW, config.account_host(), replace=True)   # checked just above
    root.close()
    try:
        suite.run()
    finally:
        root = connect()
        drop_accounts(root, config.account_host())
        root.close()


if __name__ == '__main__':
    main()
