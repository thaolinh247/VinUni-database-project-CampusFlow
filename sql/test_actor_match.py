"""Every procedure with a user parameter refuses to run unless that user is the one the
backend declared on the connection (@app_user_id). For each procedure:
  @app_user_id NULL              -> refused, database unchanged
  @app_user_id = another user    -> refused, database unchanged (same role, so only the
                                    actor check can be the reason)
  @app_user_id = the user        -> succeeds (proves the setup is otherwise valid)

Run on a fresh database (schema, seed, procedures, triggers, views):
  python3 test_actor_match.py
"""
from sec_testlib import *

suite = Suite()
test = suite.test

WATCHED = ('vehicles', 'permits', 'access_codes', 'guest_passes', 'blacklist', 'alerts',
           'parking_sessions', 'gate_events', 'audit_logs')


def state(c):
    c.commit()
    cur = c.cursor()
    cur.execute('CHECKSUM TABLE ' + ', '.join(WATCHED))
    rows = cur.fetchall()
    cur.close()
    return rows


def raw_call(c, proc, actor_id, args):
    """Call with @app_user_id = actor_id, no help from proc_testlib.call()."""
    set_actor(c, actor_id)
    cur = c.cursor()
    try:
        cur.callproc(proc, args)
    finally:
        cur.close()
        c.rollback()
        set_actor(c, None)


def check_actor_rule(c, proc, args, user_pos, other_user):
    before = state(c)
    for wrong in (None, other_user):
        try:
            raw_call(c, proc, wrong, args)
            raise Fail(f'{proc} ran with @app_user_id = {wrong}')
        except mysql.connector.Error as e:
            check('does not match @app_user_id' in e.msg, f'{proc} @app_user_id={wrong}: {e.msg}')
    eq(state(c), before, f'{proc}: database unchanged after the refusals')
    call(c, proc, *args)                         # call() sets @app_user_id = args[user_pos]
    check(ACTOR_ARG[proc] == user_pos, f'{proc}: ACTOR_ARG position')


@test('M1 owner procedures: create / revoke access code')
def _(c):
    r, other = registered(c), user(c, person(c), 'OWNER')
    check_actor_rule(c, 'sp_create_access_code', (r.user, r.vehicle, 'ENTRY', H(uid('code')), None, None), 0, other)
    code_id = q1(c, "SELECT code_id FROM access_codes WHERE vehicle_id = %s AND valid_flag = 1", (r.vehicle,))
    check_actor_rule(c, 'sp_revoke_access_code', (r.user, code_id, None), 0, other)


@test('M2 guard procedures: guest pass, override entry / exit, resolve alert')
def _(c):
    g, other = guard(c), guard(c)
    plate = H(uid('plate'))
    check_actor_rule(c, 'sp_issue_guest_pass',
                     (g, plate, b'\x00', '00G-***00', CAR, VISITOR, 'V', None, '2026-12-21 18:00:00', None, None),
                     0, other)
    r = registered(c)
    check_actor_rule(c, 'sp_guard_override_entry', (uid('req'), MAIN_IN, r.plate, g, 'check', None, None, None), 3, other)
    check_actor_rule(c, 'sp_guard_override_exit', (uid('req'), MAIN_OUT, r.plate, g, 'check', None, None, None), 3, other)
    b = registered(c)
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 't', '2026-12-01')", (b.vehicle,))
    entry(c, MAIN_IN, b.plate, card=b.card)
    alert = q1(c, "SELECT MAX(a.alert_id) FROM alerts a JOIN gate_events e ON e.event_id = a.event_id "
                  "WHERE e.vehicle_id = %s", (b.vehicle,))
    check_actor_rule(c, 'sp_resolve_alert', (g, alert), 0, other)


@test('M3 admin procedures: register, permit issue / status, assign owner, transfer, lift ban')
def _(c):
    adm, other = admin(c), admin(c)
    check_actor_rule(c, 'sp_register_vehicle', (adm, person(c), CAR, H(uid('plate')), b'x', 'm', None), 0, other)
    r = registered(c, with_permit=False)
    check_actor_rule(c, 'sp_issue_permit', (adm, r.vehicle, '2026-12-01', None, None), 0, other)
    permit = q1(c, "SELECT permit_id FROM permits WHERE vehicle_id = %s", (r.vehicle,))
    check_actor_rule(c, 'sp_set_permit_status', (adm, permit, 'SUSPENDED'), 0, other)
    _p, gv = guest_pass(c, guard(c), H(uid('plate')))
    check_actor_rule(c, 'sp_assign_owner', (adm, gv, person(c)), 0, other)
    r2 = registered(c)
    check_actor_rule(c, 'sp_transfer_vehicle', (adm, r2.vehicle, person(c), None), 0, other)
    r3 = registered(c)
    b = ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 't', '2026-12-01')", (r3.vehicle,))
    check_actor_rule(c, 'sp_lift_blacklist', (adm, b, None), 0, other)


@test('M4 the actor must also hold the role: right id, wrong role is still refused by the role check')
def _(c):
    g = guard(c)
    msg = refused_call(c, 'sp_register_vehicle', g, person(c), CAR, H(uid('plate')), b'x', 'm', None)
    check('not an active ADMIN' in msg, msg)


@test('M5 gate procedures have no user and need no actor (camera / reader input)')
def _(c):
    r = registered(c)
    set_actor(c, None)
    res, why, _s = entry(c, MAIN_IN, r.plate, card=r.card)
    eq((res, why), ('ACCEPTED', None), 'sp_entry without @app_user_id')


@test('M6 replay of an override: same guard gets the old answer; no actor, another guard, a disabled account: refused')
def _(c):
    g, other = guard(c), guard(c)
    r = registered(c)
    for proc, lane in (('sp_guard_override_entry', MAIN_IN), ('sp_guard_override_exit', MAIN_OUT)):
        args = (uid('req'), lane, r.plate, g, 'check', None, None, None)
        first = call(c, proc, *args)[5:]
        eq(first[0], 'ACCEPTED', proc)
        events = q1(c, "SELECT COUNT(*) FROM gate_events")
        eq(call(c, proc, *args)[5:], first, f'{proc}: same guard replays')

        def replay_as(actor):
            set_actor(c, actor)
            try:
                return refused(c, f"CALL {proc}(%s,%s,%s,%s,%s,@a,@b,@c)", args[:5])
            finally:
                set_actor(c, None)
        for wrong in (None, other):
            check('does not match @app_user_id' in replay_as(wrong), f'{proc}: actor {wrong}')
        ex(c, "UPDATE app_users SET is_active = FALSE WHERE user_id = %s", (g,))
        check('not an active GUARD' in replay_as(g), f'{proc}: disabled account')
        ex(c, "UPDATE app_users SET is_active = TRUE WHERE user_id = %s", (g,))
        eq(q1(c, "SELECT COUNT(*) FROM gate_events"), events, f'{proc}: nothing logged by the replays')


if __name__ == '__main__':
    suite.run([INVARIANT_CHECK])
