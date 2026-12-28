"""Tests for triggers.sql: append-only logs, audit actor, audit content, locked columns.

Run on a fresh database (schema, seed, procedures, triggers), or after test_procedures.py:
  python3 test_audit.py
Each test builds its own rows with unique labels. The clock is set per connection
(SET TIMESTAMP), so NOW() in the triggers is deterministic.
Test A7 logs in as cf_admin; it creates that MySQL account with a random password for the
run and drops it afterwards (skipped if cf_admin already exists, e.g. after roles.sql).
"""
import json
import secrets
import sys
import traceback
from proc_testlib import *

TESTS = []
failures = []


def test(name):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


def eq(got, want, what):
    check(got == want, f'{what}: got {got!r}, want {want!r}')


def refused(c, sql, args=()):
    """Run a statement expected to fail; return the error message."""
    try:
        ex(c, sql, args)
    except mysql.connector.Error as e:
        c.rollback()
        return e.msg
    raise Fail(f'should have been refused: {sql}')


def actor(c, user_id):
    ex(c, "SET @app_user_id = %s", (user_id,))


def audits(c, table, record_id):
    """Audit rows of one record, oldest first: (changed_by, action, old, new, raw_old, raw_new)."""
    rows = q(c, "SELECT changed_by, action, old_value, new_value FROM audit_logs "
                "WHERE table_name = %s AND record_id = %s ORDER BY audit_id", (table, record_id))
    load = lambda v: None if v is None else json.loads(v)
    return [(r[0], r[1], load(r[2]), load(r[3]), r[2] or '', r[3] or '') for r in rows]


def new_gate(c):
    return ex(c, "INSERT INTO gates (gate_name) VALUES (%s)", (uid('gate'),))


def n_audit(c):
    return q1(c, "SELECT COUNT(*) FROM audit_logs")


# =====================================================================
# A. Audit actor
# =====================================================================

@test('A1 root without @app_user_id is recorded as the system actor (user 0)')
def _(c):
    gid = new_gate(c)
    a = audits(c, 'gates', gid)
    eq(len(a), 1, 'audit rows'); eq(a[0][0], 0, 'changed_by'); eq(a[0][1], 'INSERT', 'action')
    check(a[0][2] is None and a[0][3]['status'] == 'ACTIVE', 'new_value snapshot')


@test('A2 @app_user_id of an active ADMIN is recorded as changed_by')
def _(c):
    adm = admin(c)
    actor(c, adm)
    gid = new_gate(c)
    ex(c, "UPDATE gates SET status = 'INACTIVE' WHERE gate_id = %s", (gid,))
    a = audits(c, 'gates', gid)
    eq([x[0] for x in a], [adm, adm], 'changed_by'); eq(a[1][1], 'UPDATE', 'action')
    eq((a[1][2]['status'], a[1][3]['status']), ('ACTIVE', 'INACTIVE'), 'old / new status')


@test('A3 @app_user_id of a GUARD or OWNER is refused and nothing is written')
def _(c):
    before = q1(c, "SELECT COUNT(*) FROM gates")
    for role_user in (guard(c), user(c, person(c), 'OWNER')):
        actor(c, role_user)
        msg = refused(c, "INSERT INTO gates (gate_name) VALUES (%s)", (uid('gate'),))
        check('not an active ADMIN' in msg, msg)
    eq(q1(c, "SELECT COUNT(*) FROM gates"), before, 'gates unchanged')


@test('A4 inactive ADMIN account, ADMIN of an INACTIVE person, system actor: refused')
def _(c):
    off = admin(c)
    ex(c, "UPDATE app_users SET is_active = FALSE WHERE user_id = %s", (off,))
    gone = user(c, person(c, FACULTY_STAFF, status='INACTIVE'), 'ADMIN')
    for uid_ in (off, gone, 0, 999999):
        actor(c, uid_)
        check('not an active ADMIN' in refused(c, "INSERT INTO gates (gate_name) VALUES (%s)",
                                                (uid('gate'),)), f'user {uid_}')


@test('A5 a refused audit rolls back the whole statement (no row, no audit)')
def _(c):
    gid, g = new_gate(c), guard(c)
    n = n_audit(c)
    actor(c, g)
    refused(c, "UPDATE gates SET status = 'INACTIVE' WHERE gate_id = %s", (gid,))
    eq(q1(c, "SELECT status FROM gates WHERE gate_id = %s", (gid,)), 'ACTIVE', 'gate unchanged')
    eq(n_audit(c), n, 'no audit row')


@test('A6 a failed change writes no audit row (frozen policy edit)')
def _(c):
    r = registered(c)
    pid = ex(c, "INSERT INTO access_policies (vehicle_type_id, action, priority, max_dwell_minutes) "
                "VALUES (%s, 'ALLOW', 5, 600)", (MOTORCYCLE,))
    entry(c, MAIN_IN, r.plate, card=r.card)
    used = q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE policy_id = %s", (pid,))
    check(used == 1, 'session uses the policy')
    n = n_audit(c)
    refused(c, "UPDATE access_policies SET priority = 6 WHERE policy_id = %s", (pid,))
    eq(n_audit(c), n, 'no audit for a refused update')
    ex(c, "UPDATE access_policies SET status = 'INACTIVE' WHERE policy_id = %s", (pid,))
    eq(audits(c, 'access_policies', pid)[-1][3]['status'], 'INACTIVE', 'deactivation audited')


@test('A7 cf_admin login: refused without @app_user_id, recorded with it')
def _(c):
    if q1(c, "SELECT COUNT(*) FROM mysql.user WHERE user = 'cf_admin'"):
        print('     (skipped: cf_admin already exists; covered by test_permissions.py)')
        return
    pw = secrets.token_urlsafe(24)
    acct = f"'cf_admin'@'{config.account_host()}'"
    ex(c, f"CREATE USER {acct} IDENTIFIED BY %s", (pw,))
    try:
        ex(c, f"GRANT SELECT, INSERT, UPDATE ON campusflow.gates TO {acct}")
        adm = admin(c)
        a = config.connect('cf_admin', pw)
        try:
            msg = refused(a, "INSERT INTO gates (gate_name) VALUES (%s)", (uid('gate'),))
            check('must be set by the application' in msg, msg)
            actor(a, adm)
            gid = new_gate(a)
            eq(audits(c, 'gates', gid)[0][0], adm, 'changed_by')
        finally:
            a.close()
    finally:
        ex(c, f"DROP USER {acct}")


# =====================================================================
# B. Audit content
# =====================================================================

@test('B1 password_hash never reaches audit_logs; a change is a flag')
def _(c):
    h1, h2 = '$2b$12$' + secrets.token_hex(20), '$2b$12$' + secrets.token_hex(20)
    pid = person(c)
    u = ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,%s,'OWNER')",
           (pid, uid('u'), h1))
    ex(c, "UPDATE app_users SET password_hash = %s WHERE user_id = %s", (h2, u))
    ex(c, "UPDATE app_users SET is_active = FALSE WHERE user_id = %s", (u,))
    a = audits(c, 'app_users', u)
    eq([x[1] for x in a], ['INSERT', 'UPDATE', 'UPDATE'], 'actions')
    for row in a:
        check(h1 not in row[4] + row[5] and h2 not in row[4] + row[5], 'hash text in audit')
        check('password_hash' not in row[4] + row[5], 'password_hash key in audit')
    eq((a[1][3]['password_changed'], a[2][3]['password_changed']), (True, False), 'password_changed flags')


@test('B2 phone_enc never reaches audit_logs; set / changed are flags')
def _(c):
    p = ex(c, "INSERT INTO persons (person_type_id, full_name, email, phone_enc) VALUES (%s,%s,%s,%s)",
           (STUDENT, 'Phone Test', uid('e') + '@test.local', b'\x01\x02cipher-1'))
    ex(c, "UPDATE persons SET phone_enc = %s WHERE person_id = %s", (b'\x01\x02cipher-2', p))
    ex(c, "UPDATE persons SET full_name = 'Phone Test 2' WHERE person_id = %s", (p,))
    a = audits(c, 'persons', p)
    for row in a:
        check('phone_enc' not in row[4] + row[5] and 'cipher' not in row[4] + row[5], 'phone in audit')
    eq(a[0][3]['phone_set'], True, 'phone_set')
    eq((a[1][3]['phone_changed'], a[2][3]['phone_changed']), (True, False), 'phone_changed flags')


@test('B3 card_uid_hmac never reaches audit_logs')
def _(c):
    r = registered(c)
    ex(c, "UPDATE cards SET status = 'SUSPENDED' WHERE card_id = %s", (r.card_id,))
    a = audits(c, 'cards', r.card_id)
    eq([x[1] for x in a], ['INSERT', 'UPDATE'], 'actions')
    for row in a:
        check('card_uid' not in row[4] + row[5], 'card_uid_hmac key in audit')
    eq(a[0][3]['person_id'], r.person, 'holder recorded')


@test('B4 an UPDATE that changes nothing writes no audit row')
def _(c):
    gid = new_gate(c)
    n = n_audit(c)
    ex(c, "UPDATE gates SET status = 'ACTIVE' WHERE gate_id = %s", (gid,))
    eq(n_audit(c), n, 'audit rows')


@test('B5 DELETE of an unused policy is audited with the full old row')
def _(c):
    adm = admin(c)
    actor(c, adm)
    pid = ex(c, "INSERT INTO access_policies (action, priority) VALUES ('DENY', 1)")
    ex(c, "DELETE FROM access_policies WHERE policy_id = %s", (pid,))
    a = audits(c, 'access_policies', pid)
    eq([x[1] for x in a], ['INSERT', 'DELETE'], 'actions')
    eq((a[1][0], a[1][2]['action'], a[1][3]), (adm, 'DENY', None), 'delete row')


# =====================================================================
# C. Append-only logs
# =====================================================================

@test('C1 gate_events reject UPDATE and DELETE')
def _(c):
    r = registered(c)
    entry(c, MAIN_IN, r.plate, card=r.card)
    eid = q1(c, "SELECT MAX(event_id) FROM gate_events WHERE vehicle_id = %s", (r.vehicle,))
    check('append-only' in refused(c, "UPDATE gate_events SET reject_reason = NULL WHERE event_id = %s", (eid,)), 'update')
    check('append-only' in refused(c, "DELETE FROM gate_events WHERE event_id = %s", (eid,)), 'delete')


@test('C2 audit_logs reject UPDATE and DELETE')
def _(c):
    new_gate(c)
    aid = q1(c, "SELECT MAX(audit_id) FROM audit_logs")
    check('append-only' in refused(c, "UPDATE audit_logs SET changed_by = 0 WHERE audit_id = %s", (aid,)), 'update')
    check('append-only' in refused(c, "DELETE FROM audit_logs WHERE audit_id = %s", (aid,)), 'delete')


# =====================================================================
# D. Locked columns and rules
# =====================================================================

@test('D1 persons can never be VISITOR / DELIVERY (insert or update)')
def _(c):
    for t in (VISITOR, DELIVERY):
        check('guest types' in refused(c, "INSERT INTO persons (person_type_id, full_name, email) "
                                          "VALUES (%s,'X',%s)", (t, uid('e'))), f'insert type {t}')
    p = person(c)
    check('guest types' in refused(c, "UPDATE persons SET person_type_id = %s WHERE person_id = %s",
                                   (VISITOR, p)), 'update to VISITOR')
    ex(c, "UPDATE persons SET person_type_id = %s WHERE person_id = %s", (FACULTY_STAFF, p))   # other types: fine


@test('D2 system actor is locked: no edit, no delete, no account or card on its person')
def _(c):
    for sql in ("UPDATE app_users SET is_active = TRUE WHERE user_id = 0",
                "UPDATE app_users SET password_hash = 'x' WHERE user_id = 0",
                "DELETE FROM app_users WHERE user_id = 0",
                "UPDATE persons SET status = 'ACTIVE' WHERE person_id = 0",
                "DELETE FROM persons WHERE person_id = 0"):
        check('system actor' in refused(c, sql), sql)
    check('reserved' in refused(c, "INSERT INTO app_users (person_id, username, password_hash, role) "
                                   "VALUES (0, %s, 'x', 'ADMIN')", (uid('u'),)), 'account on person 0')
    check('reserved' in refused(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (0, %s)",
                                (H(uid('card')),)), 'card on person 0')
    eq(q(c, "SELECT is_active FROM app_users WHERE user_id = 0"), [(0,)], 'still inactive')


@test('D3 app_users keep person, role and username; is_active / password_hash may change')
def _(c):
    u = user(c, person(c), 'OWNER')
    for col, val in (('role', 'ADMIN'), ('username', uid('u')), ('person_id', person(c))):
        check('cannot change' in refused(c, f"UPDATE app_users SET {col} = %s WHERE user_id = %s", (val, u)), col)
    ex(c, "UPDATE app_users SET is_active = FALSE, password_hash = 'y' WHERE user_id = %s", (u,))


@test('D4 cards keep holder, UID and issue time; status may change')
def _(c):
    r = registered(c)
    for col, val in (('person_id', person(c)), ('card_uid_hmac', H(uid('card'))),
                     ('issued_at', '2020-01-01')):
        check('cannot change' in refused(c, f"UPDATE cards SET {col} = %s WHERE card_id = %s",
                                         (val, r.card_id)), col)
    ex(c, "UPDATE cards SET status = 'REVOKED' WHERE card_id = %s", (r.card_id,))


@test('D5 gate_lanes keep gate; direction, name and status may change')
def _(c):
    gid = new_gate(c)
    lid = ex(c, "INSERT INTO gate_lanes (gate_id, lane_name, direction) VALUES (%s, 'IN-1', 'IN')", (gid,))
    check('cannot change' in refused(c, "UPDATE gate_lanes SET gate_id = 1 WHERE lane_id = %s", (lid,)), 'gate')
    ex(c, "UPDATE gate_lanes SET direction = 'OUT', lane_name = 'OUT-A', status = 'INACTIVE' WHERE lane_id = %s", (lid,))
    eq(q(c, "SELECT direction, lane_name, status FROM gate_lanes WHERE lane_id = %s", (lid,)),
       [('OUT', 'OUT-A', 'INACTIVE')], 'editable lane fields')


@test('D6 person type names cannot change (VISITOR -> GUEST would break guest passes)')
def _(c):
    check('cannot change' in refused(c, "UPDATE person_types SET name = 'GUEST' WHERE name = 'VISITOR'"), 'rename')
    eq(q1(c, "SELECT COUNT(*) FROM person_types WHERE name IN ('VISITOR', 'DELIVERY')"), 2, 'names intact')
    vt = ex(c, "INSERT INTO vehicle_types (name) VALUES (%s)", (uid('vt')[:30],))
    ex(c, "UPDATE vehicle_types SET name = %s WHERE vehicle_type_id = %s", (uid('vt2')[:30], vt))  # allowed


@test('D7 blacklist: shorten only, never into the past; other columns locked')
def _(c):
    r = registered(c)
    b = ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'test', '2026-12-01')",
           (r.vehicle,))
    ex(c, "UPDATE blacklist SET valid_until = '2027-03-01' WHERE blacklist_id = %s", (b,))      # NULL -> date
    ex(c, "UPDATE blacklist SET valid_until = '2027-02-01' WHERE blacklist_id = %s", (b,))      # earlier
    for val in ('2027-04-01', None):
        check('only be shortened' in refused(c, "UPDATE blacklist SET valid_until = %s WHERE blacklist_id = %s",
                                             (val, b)), f'lengthen to {val}')
    check('only be shortened' in refused(c, "UPDATE blacklist SET valid_until = '2026-12-10' "
                                            "WHERE blacklist_id = %s", (b,)), 'end in the past')
    ex(c, "UPDATE blacklist SET valid_until = NOW() WHERE blacklist_id = %s", (b,))             # end now
    for col, val in (('reason', 'other'), ('valid_from', '2026-11-01'), ('vehicle_id', registered(c).vehicle)):
        check('only valid_until' in refused(c, f"UPDATE blacklist SET {col} = %s WHERE blacklist_id = %s",
                                            (val, b)), col)
    eq(len(audits(c, 'blacklist', b)), 4, 'insert + 3 updates audited')


@test('D8 blacklist: delete only before the ban starts (same second counts as not started)')
def _(c):
    r = registered(c)
    started = ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'x', '2026-12-01')",
                 (r.vehicle,))
    check('cannot be deleted' in refused(c, "DELETE FROM blacklist WHERE blacklist_id = %s", (started,)), 'started')
    future = ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'x', '2027-01-01')",
                (r.vehicle,))
    same_second = ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s, 'x')", (r.vehicle,))  # valid_from = NOW()
    for b in (future, same_second):
        ex(c, "DELETE FROM blacklist WHERE blacklist_id = %s", (b,))
        eq([x[1] for x in audits(c, 'blacklist', b)], ['INSERT', 'DELETE'], f'ban {b} audited')
        check(audits(c, 'blacklist', b)[1][2]['reason'] == 'x', 'old row kept in audit')


# =====================================================================

def main():
    for name, fn in TESTS:
        c = connect()
        try:
            fn(c)
            print('PASS |', name)
        except Fail as e:
            failures.append(name); print('FAIL |', name, '|', e)
        except Exception as e:
            failures.append(name); print('ERROR|', name, '|', repr(e)); traceback.print_exc()
        finally:
            c.close()
    c = connect()
    orphan = q1(c, "SELECT COUNT(*) FROM audit_logs a LEFT JOIN app_users u ON u.user_id = a.changed_by "
                   "WHERE u.user_id IS NULL")
    if orphan:
        failures.append('audit actor exists'); print('FAIL | audit rows with an unknown actor:', orphan)
    else:
        print('PASS | every audit row names an existing account')
    print(f'{len(TESTS) + 1 - len(failures)} passed, {len(failures)} failed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
