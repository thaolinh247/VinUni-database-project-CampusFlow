"""Procedure-level tests for CampusFlow (docs/test_plan.md: P1-P8, R1-R26, Q1-Q2, T1-T6,
plus extra checks for the procedures' own refusals).

Every gate call goes through sp_entry / sp_exit / sp_guard_override_*, the same way the
gate simulator does. Every test also checks the log: exactly one gate_events row per
request_id, with the expected result and reject_reason.

Run on a fresh database:
  mysql -u root < schema.sql && mysql -u root < seed_minimal.sql
  mysql -u root campusflow < procedures.sql && mysql -u root campusflow < jobs.sql
  mysql -u root campusflow < views.sql          (R32 reads sp_owner_codes)
  python3 test_procedures.py
"""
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


def logged(c, rid_or_none=None, *, vehicle=None, last=None):
    """The gate_events rows of a vehicle (newest last)."""
    return q(c, "SELECT request_id, result, reject_reason, lane_id, session_id, card_id, code_id, "
                "guest_pass_id, guard_user_id, direction FROM gate_events "
                "WHERE vehicle_id = %s ORDER BY event_id", (vehicle,))


def gate(c, fn, *args, want=None, reason=None, **kw):
    """Run one gate call with a fresh request_id and check result + its single log row."""
    rid = uid('req')
    res, rr, sid = fn(c, *args, rid=rid, **kw)
    if want:
        eq(res, want, f'{fn.__name__} result')
    if reason is not None or want == 'ACCEPTED':
        eq(rr, reason, f'{fn.__name__} reject_reason')
    rows = q(c, "SELECT result, reject_reason FROM gate_events WHERE request_id = %s", (rid,))
    eq(len(rows), 1, f'gate_events rows for {rid}')
    eq(rows[0], (res, rr), f'logged result for {rid}')
    return res, rr, sid, rid


def alerts(c, alert_type, *, session=None, vehicle=None, unresolved=False):
    sql = ("SELECT COUNT(*) FROM alerts a LEFT JOIN gate_events e ON e.event_id = a.event_id "
           "WHERE a.alert_type = %s")
    args = [alert_type]
    if session is not None:
        sql += " AND a.session_id = %s"; args.append(session)
    if vehicle is not None:
        sql += " AND e.vehicle_id = %s"; args.append(vehicle)
    if unresolved:
        sql += " AND a.resolved_at IS NULL"
    return q1(c, sql, args)


def session_row(c, sid):
    rows = q(c, "SELECT vehicle_id, permit_id, guest_pass_id, entry_card_id, entry_code_id, exit_code_id, "
                "entry_lane_id, exit_lane_id, policy_id, applied_person_type_id, applied_max_dwell_minutes, "
                "exit_time FROM parking_sessions WHERE session_id = %s", (sid,))
    keys = ('vehicle', 'permit', 'pass', 'card', 'entry_code', 'exit_code', 'entry_lane', 'exit_lane',
            'policy', 'ptype', 'dwell', 'exit_time')
    return dict(zip(keys, rows[0])) if rows else None


def code_row(c, code_id):
    rows = q(c, "SELECT used_at, revoked_at, valid_flag FROM access_codes WHERE code_id = %s",
             (code_id,))
    return dict(zip(('used', 'revoked', 'valid'), rows[0]))


# =====================================================================
# Positive flows
# =====================================================================

@test('P1 owner card + valid permit, IN lane')
def _(c):
    r = registered(c)
    res, rr, sid, rid = gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    s = session_row(c, sid)
    eq((s['vehicle'], s['permit'], s['card'], s['entry_lane']), (r.vehicle, r.permit, r.card_id, MAIN_IN), 'session')
    eq((s['policy'], s['dwell'], s['ptype']), (None, None, STUDENT), 'no policy for a student by day')
    ev = q(c, "SELECT lane_id, card_id, session_id, direction FROM gate_events WHERE request_id=%s", (rid,))[0]
    eq(ev, (MAIN_IN, r.card_id, sid, 'IN'), 'event matches session')


@test('P1b DELIVERY guest pass gets the winning ALLOW policy (P3, 30 min)')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    guest_pass(c, g, plate, ptype=DELIVERY)
    res, rr, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    s = session_row(c, sid)
    p3 = q1(c, "SELECT policy_id FROM access_policies WHERE person_type_id=%s AND action='ALLOW'", (DELIVERY,))
    eq((s['policy'], s['dwell'], s['ptype']), (p3, 30, DELIVERY), 'policy snapshot')


@test('P2 ENTRY code of the same vehicle, not expired')
def _(c):
    r = registered(c)
    code_id, tok = new_code(c, r, 'ENTRY')
    res, rr, sid, _ = gate(c, entry, MAIN_IN, r.plate, code=tok, want='ACCEPTED')
    s = session_row(c, sid)
    eq((s['entry_code'], s['card'], s['permit']), (code_id, None, r.permit), 'session uses code + owner permit')
    cr = code_row(c, code_id)
    check(cr['used'] is not None and cr['revoked'] is None, f'code used, not revoked: {cr}')


@test('P3 EXIT code made during the session, at another gate')
def _(c):
    r = registered(c)
    _, _, sid, _ = gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    set_now(c, '2026-12-21 10:30:00')
    code_id, tok = new_code(c, r, 'EXIT')
    gate(c, exit_, SIDE_OUT, r.plate, code=tok, want='ACCEPTED')
    s = session_row(c, sid)
    eq((s['exit_code'], s['exit_lane']), (code_id, SIDE_OUT), 'closed with exit code at side gate')
    cross = q1(c, "SELECT el.gate_id <> xl.gate_id FROM parking_sessions s JOIN gate_lanes el ON el.lane_id = s.entry_lane_id "
                  "JOIN gate_lanes xl ON xl.lane_id = s.exit_lane_id WHERE s.session_id = %s", (sid,))
    eq(cross, 1, 'cross-gate exit visible through lanes')
    check(code_row(c, code_id)['used'] is not None, 'code used')


@test('P4 owner card exit revokes the valid EXIT code')
def _(c):
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    code_id, _ = new_code(c, r, 'EXIT')
    gate(c, exit_, SIDE_OUT, r.plate, card=r.card, want='ACCEPTED')
    cr = code_row(c, code_id)
    check(cr['revoked'] is not None and cr['used'] is None, f'EXIT code revoked: {cr}')


@test('P5 guest pass, ownerless vehicle, VISITOR, daytime: entry and exit')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    pass_id, vid = guest_pass(c, g, plate)
    eq(q1(c, "SELECT owner_person_id IS NULL FROM vehicles WHERE vehicle_id=%s", (vid,)), 1, 'ownerless row created')
    _, _, sid, rid = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    s = session_row(c, sid)
    eq((s['pass'], s['permit'], s['ptype']), (pass_id, None, VISITOR), 'guest session')
    eq(q1(c, "SELECT guest_pass_id FROM gate_events WHERE request_id=%s", (rid,)), pass_id, 'pass logged')
    set_now(c, '2026-12-21 11:00:00')
    gate(c, exit_, SIDE_OUT, plate, want='ACCEPTED')
    check(session_row(c, sid)['exit_time'] is not None, 'closed')


@test('P6 same request_id sent twice')
def _(c):
    r = registered(c)
    rid = uid('req')
    first = entry(c, MAIN_IN, r.plate, card=r.card, rid=rid)
    second = entry(c, MAIN_IN, r.plate, card=r.card, rid=rid)
    eq(first[0], 'ACCEPTED', 'first accepted')
    eq(second, first, 'second returns the first result')
    eq(q1(c, "SELECT COUNT(*) FROM gate_events WHERE request_id=%s", (rid,)), 1, 'one event')
    eq(q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s", (r.vehicle,)), 1, 'one session')
    rej_rid = uid('req')                               # a rejected result is replayed too
    a = entry(c, MAIN_OUT, r.plate, card=r.card, rid=rej_rid)
    b = entry(c, MAIN_OUT, r.plate, card=r.card, rid=rej_rid)
    eq(a, b, 'rejected replay'); eq(a[1], 'WRONG_DIRECTION', 'reason')


@test('P7 guard override entry, registered vehicle with valid permit')
def _(c):
    r = registered(c); g = guard(c)
    _, _, sid, rid = gate(c, override_entry, MAIN_IN, r.plate, g, want='ACCEPTED')
    ev = q(c, "SELECT guard_user_id, override_reason, card_id FROM gate_events WHERE request_id=%s", (rid,))[0]
    eq(ev, (g, 'guard check', None), 'override logged')
    eq(alerts(c, 'MANUAL_OVERRIDE', session=sid), 1, 'MANUAL_OVERRIDE alert')
    eq(session_row(c, sid)['permit'], r.permit, 'session uses owner permit')
    # override exit closes it; a second MANUAL_OVERRIDE for the same session is allowed
    gate(c, override_exit, MAIN_OUT, r.plate, g, want='ACCEPTED')
    eq(alerts(c, 'MANUAL_OVERRIDE', session=sid), 2, 'entry + exit override alerts')


@test('P7b override exit with no open session: only logged')
def _(c):
    r = registered(c); g = guard(c)
    _, _, sid, rid = gate(c, override_exit, MAIN_OUT, r.plate, g, want='ACCEPTED')
    eq(sid, None, 'no session')
    eq(q1(c, "SELECT COUNT(*) FROM alerts a JOIN gate_events e ON e.event_id=a.event_id "
             "WHERE e.request_id=%s AND a.alert_type='MANUAL_OVERRIDE'", (rid,)), 1, 'MANUAL_OVERRIDE')


@test('P7c override refused for a non-guard caller or without a reason')
def _(c):
    r = registered(c)
    msg = call_refused(c, 'sp_guard_override_entry', uid('req'), MAIN_IN, r.plate, r.user, 'x', None, None, None)
    check('GUARD' in msg, msg)
    g = guard(c)
    msg = call_refused(c, 'sp_guard_override_entry', uid('req'), MAIN_IN, r.plate, g, '  ', None, None, None)
    check('reason' in msg, msg)


@test('P8 sp_transfer_vehicle on a clean vehicle')
def _(c):
    r = registered(c); a = admin(c)
    code_id, _ = new_code(c, r, 'ENTRY')
    buyer = person(c, FACULTY_STAFF)
    res = call(c, 'sp_transfer_vehicle', a, r.vehicle, buyer, None)
    new_vid = res[3]
    eq(q1(c, "SELECT status FROM vehicles WHERE vehicle_id=%s", (r.vehicle,)), 'RETIRED', 'old row retired')
    eq(q1(c, "SELECT status FROM permits WHERE permit_id=%s", (r.permit,)), 'REVOKED', 'permit revoked')
    check(code_row(c, code_id)['revoked'] is not None, 'code revoked')
    eq(q(c, "SELECT owner_person_id, status, plate_hmac = %s FROM vehicles WHERE vehicle_id=%s", (r.plate, new_vid)),
       [(buyer, 'ACTIVE', 1)], 'new row for buyer, same plate')
    eq(q1(c, "SELECT COUNT(*) FROM audit_logs WHERE table_name='vehicles' AND record_id IN (%s,%s)",
          (r.vehicle, new_vid)), 2, 'audited')
    # old owner's card no longer opens it (new row, no permit)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='CARD_INVALID')


# =====================================================================
# Rejections
# =====================================================================

@test('R1 expired permit + owner card')
def _(c):
    r = registered(c, permit_from='2026-01-01', permit_until='2026-06-01')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='PERMIT_INVALID')


@test('R1b SUSPENDED permit + owner card')
def _(c):
    r = registered(c)
    ex(c, "UPDATE permits SET status='SUSPENDED' WHERE permit_id=%s", (r.permit,))
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='PERMIT_INVALID')


@test('R2 expired permit + guard override')
def _(c):
    r = registered(c, permit_from='2026-01-01', permit_until='2026-06-01'); g = guard(c)
    gate(c, override_entry, MAIN_IN, r.plate, g, want='REJECTED', reason='PERMIT_INVALID')
    eq(q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s", (r.vehicle,)), 0, 'no session')
    eq(alerts(c, 'MANUAL_OVERRIDE', vehicle=r.vehicle), 0, 'no override alert for a refused override')


@test('R3 permit expires while on campus: no new EXIT code, card exit still works')
def _(c):
    r = registered(c, permit_from='2026-09-01', permit_until='2026-12-21 12:00:00')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    set_now(c, '2026-12-21 13:00:00')
    msg = call_refused(c, 'sp_create_access_code', r.user, r.vehicle, 'EXIT', H(uid('code')), None, None)
    check('permit' in msg, msg)
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')


@test('R4 blacklisted vehicle, 3 attempts')
def _(c):
    r = registered(c)
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s,'test','2026-12-01')", (r.vehicle,))
    for _ in range(3):
        gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='BLACKLISTED')
    eq(alerts(c, 'BLACKLIST_HIT', vehicle=r.vehicle, unresolved=True), 1, 'one unresolved BLACKLIST_HIT')
    g = guard(c)
    gate(c, override_entry, MAIN_IN, r.plate, g, want='REJECTED', reason='BLACKLISTED')
    # after the alert is resolved, the next attempt raises a new one
    ex(c, "UPDATE alerts a JOIN gate_events e ON e.event_id=a.event_id SET a.resolved_at=NOW(3), a.resolved_by=%s "
          "WHERE e.vehicle_id=%s AND a.alert_type='BLACKLIST_HIT'", (g, r.vehicle))
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='BLACKLISTED')
    eq(alerts(c, 'BLACKLIST_HIT', vehicle=r.vehicle, unresolved=True), 1, 'new unresolved alert')


@test('R5 guest pass after the vehicle was given an owner')
def _(c):
    g = guard(c); a = admin(c)
    plate = H(uid('plate'))
    pass_id, vid = guest_pass(c, g, plate)
    owner = person(c)
    call(c, 'sp_assign_owner', a, vid, owner)
    eq(q1(c, "SELECT status FROM guest_passes WHERE guest_pass_id=%s", (pass_id,)), 'REVOKED', 'pass revoked')
    gate(c, entry, MAIN_IN, plate, want='REJECTED', reason='NO_CREDENTIAL')


@test('R5b assign owner refused while on campus, for a VISITOR person, or an owned vehicle')
def _(c):
    g = guard(c); a = admin(c)
    plate = H(uid('plate'))
    _, vid = guest_pass(c, g, plate)
    gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    check('on campus' in call_refused(c, 'sp_assign_owner', a, vid, person(c)), 'on campus')
    gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    # A VISITOR person cannot exist at all (triggers.sql: trg_persons_rules_ins), so the
    # procedure's own VISITOR check is defence in depth and cannot be reached with real data.
    try:
        person(c, VISITOR)
        raise Fail('a VISITOR person was created')
    except mysql.connector.Error as e:
        c.rollback()
        check('guest types' in e.msg, 'visitor person refused by trigger')
    r = registered(c)
    check('already has an owner' in call_refused(c, 'sp_assign_owner', a, r.vehicle, person(c)), 'owned')


@test('R6 guest pass for an owned vehicle (issue attempt)')
def _(c):
    r = registered(c); g = guard(c)
    msg = call_refused(c, 'sp_issue_guest_pass', g, r.plate, b'\x00', 'x', CAR, VISITOR, 'V', None,
                       '2026-12-21 18:00:00', None, None)
    check('owner' in msg, msg)


@test('R6b guest pass refused for a STUDENT type, a non-guard, a past expiry, a vehicle on campus')
def _(c):
    g = guard(c); r = registered(c)
    plate = H(uid('plate'))
    args = lambda who, pt, until: (who, plate, b'\x00', 'x', CAR, pt, 'V', None, until, None, None)
    check('VISITOR' in call_refused(c, 'sp_issue_guest_pass', *args(g, STUDENT, '2026-12-21 18:00:00')), 'type')
    check('GUARD' in call_refused(c, 'sp_issue_guest_pass', *args(r.user, VISITOR, '2026-12-21 18:00:00')), 'role')
    check('future' in call_refused(c, 'sp_issue_guest_pass', *args(g, VISITOR, '2026-12-21 09:00:00')), 'past')
    guest_pass(c, g, plate)
    gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    check('on campus' in call_refused(c, 'sp_issue_guest_pass', *args(g, VISITOR, '2026-12-21 18:00:00')), 'on campus')


@test('R6c a new guest pass replaces an unused one; a used pass cannot enter again')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    p1, vid = guest_pass(c, g, plate)
    p2, vid2 = guest_pass(c, g, plate)
    eq(vid2, vid, 'same vehicle row reused')
    eq(q1(c, "SELECT status FROM guest_passes WHERE guest_pass_id=%s", (p1,)), 'REVOKED', 'old unused pass revoked')
    _, _, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    eq(session_row(c, sid)['pass'], p2, 'newest pass used')
    gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    gate(c, entry, MAIN_IN, plate, want='REJECTED', reason='PASS_INVALID')


@test('R7 expired ENTRY code (scheduled event not yet run)')
def _(c):
    r = registered(c)
    code_id, tok = new_code(c, r, 'ENTRY')
    set_now(c, '2026-12-21 11:00:00')                       # exactly 1 h later: expired (end exclusive)
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='REJECTED', reason='CODE_EXPIRED')


@test('R8 code of vehicle B shown with plate of vehicle A')
def _(c):
    a = registered(c); b = registered(c)
    a_code, _ = new_code(c, a, 'ENTRY')
    b_code, b_tok = new_code(c, b, 'ENTRY')
    _, _, _, rid = gate(c, entry, MAIN_IN, a.plate, code=b_tok, want='REJECTED', reason='CODE_MISMATCH')
    ev = q(c, "SELECT vehicle_id, code_id FROM gate_events WHERE request_id=%s", (rid,))[0]
    eq(ev, (a.vehicle, None), 'logged with A, code_id NULL')
    eq((code_row(c, a_code)['valid'], code_row(c, b_code)['valid']), (1, 1), 'both codes untouched')


@test('R9 unusable codes: each rejected for its own reason; the valid code keeps working')
def _(c):
    r, other = registered(c), registered(c)
    _, other_tok = new_code(c, other, 'ENTRY')
    _, old_tok = new_code(c, r, 'ENTRY')
    code_id, tok = new_code(c, r, 'ENTRY')                    # revokes the old one
    for _i in range(6):                                       # no lock-out: a stranger cannot disable a code
        gate(c, entry, MAIN_IN, r.plate, code=H(uid('wrong')), want='REJECTED', reason='UNKNOWN_CODE')
    gate(c, entry, MAIN_IN, r.plate, code=other_tok, want='REJECTED', reason='CODE_MISMATCH')
    gate(c, entry, MAIN_IN, r.plate, code=old_tok, want='REJECTED', reason='CODE_REVOKED')
    eq(code_row(c, code_id), {'used': None, 'revoked': None, 'valid': 1}, 'valid code untouched')
    _, _, sid, _ = gate(c, entry, MAIN_IN, r.plate, code=tok, want='ACCEPTED')
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CODE_WRONG_TYPE')
    for _i in range(6):
        gate(c, exit_, MAIN_OUT, r.plate, code=H(uid('wrong')), want='REJECTED', reason='UNKNOWN_CODE')
    _, out = new_code(c, r, 'EXIT')
    gate(c, exit_, MAIN_OUT, r.plate, code=out, want='ACCEPTED')
    set_now(c, '2026-12-21 10:10:00')
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='REJECTED', reason='CODE_USED')
    gate(c, entry, MAIN_IN, r.plate, code=out, want='REJECTED', reason='CODE_WRONG_TYPE')


@test('R10 EXIT code from session S1 used in S2')
def _(c):
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    _, tok = new_code(c, r, 'EXIT')
    set_now(c, '2026-12-21 10:10:00')
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')
    set_now(c, '2026-12-21 10:20:00')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CODE_REVOKED')


@test('R11 entry at an OUT lane, exit at an IN lane')
def _(c):
    r = registered(c)
    gate(c, entry, MAIN_OUT, r.plate, card=r.card, want='REJECTED', reason='WRONG_DIRECTION')
    gate(c, exit_, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='WRONG_DIRECTION')
    eq(q1(c, "SELECT GROUP_CONCAT(direction ORDER BY event_id) FROM gate_events WHERE vehicle_id=%s", (r.vehicle,)),
       'IN,OUT', 'direction = operation requested')


@test('R12 entry while the vehicle already has an open session')
def _(c):
    r = registered(c)
    _, _, sid, _ = gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    _, _, dup_sid, rid = gate(c, entry, SIDE_IN, r.plate, card=r.card, want='REJECTED', reason='DUPLICATE_ENTRY')
    eq(dup_sid, sid, 'returns the open session')
    eq(q1(c, "SELECT session_id FROM gate_events WHERE request_id=%s", (rid,)), sid, 'event linked to open session')
    eq(alerts(c, 'DUPLICATE_ENTRY', session=sid), 1, 'DUPLICATE_ENTRY alert on the open session')
    gate(c, entry, SIDE_IN, r.plate, card=r.card, want='REJECTED', reason='DUPLICATE_ENTRY')
    eq(alerts(c, 'DUPLICATE_ENTRY', session=sid), 1, 'still one alert per session')


@test('R13 exit with no open session')
def _(c):
    r = registered(c)
    _, _, _, rid = gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='REJECTED', reason='NO_OPEN_SESSION')
    eq(q1(c, "SELECT COUNT(*) FROM alerts a JOIN gate_events e ON e.event_id=a.event_id WHERE e.request_id=%s "
             "AND a.alert_type='EXIT_WITHOUT_SESSION' AND a.session_id IS NULL", (rid,)), 1, 'EXIT_WITHOUT_SESSION')


@test('R14 side gate 23:00 (P1) / visitor 23:00 (P2)')
def _(c):
    r = registered(c); g = guard(c)
    set_now(c, '2026-12-21 23:00:00')
    gate(c, entry, SIDE_IN, r.plate, card=r.card, want='REJECTED', reason='POLICY_DENY')
    plate = H(uid('plate'))
    guest_pass(c, g, plate, valid_until='2026-12-22 08:00:00')
    gate(c, entry, MAIN_IN, plate, want='REJECTED', reason='POLICY_DENY')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')     # student at main gate: allowed


@test('R15 inactive gate or lane')
def _(c):
    r = registered(c)
    try:
        ex(c, "UPDATE gates SET status='INACTIVE' WHERE gate_id=2")
        gate(c, entry, SIDE_IN, r.plate, card=r.card, want='REJECTED', reason='GATE_INACTIVE')
        ex(c, "UPDATE gates SET status='ACTIVE' WHERE gate_id=2")
        ex(c, "UPDATE gate_lanes SET status='INACTIVE' WHERE lane_id=%s", (SIDE_IN,))
        gate(c, entry, SIDE_IN, r.plate, card=r.card, want='REJECTED', reason='LANE_INACTIVE')
        gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
        ex(c, "UPDATE gate_lanes SET status='INACTIVE' WHERE lane_id=%s", (SIDE_OUT,))
        gate(c, exit_, SIDE_OUT, r.plate, card=r.card, want='REJECTED', reason='LANE_INACTIVE')
    finally:
        ex(c, "UPDATE gates SET status='ACTIVE'")
        ex(c, "UPDATE gate_lanes SET status='ACTIVE'")


@test('R16 owner cancels a valid code, then it is scanned')
def _(c):
    r = registered(c)
    code_id, tok = new_code(c, r, 'ENTRY')
    res = call(c, 'sp_revoke_access_code', r.user, code_id, None)
    eq(res[2], 1, 'revoked')
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='REJECTED', reason='CODE_REVOKED')
    eq(call(c, 'sp_revoke_access_code', r.user, code_id, None)[2], 0, 'second cancel: nothing to do')
    code2, tok2 = new_code(c, r, 'ENTRY')
    gate(c, entry, MAIN_IN, r.plate, code=tok2, want='ACCEPTED')


@test('R17 someone other than the owner tries to cancel the code')
def _(c):
    r = registered(c); other = registered(c)
    code_id, _ = new_code(c, r, 'ENTRY')
    msg = call_refused(c, 'sp_revoke_access_code', other.user, code_id, None)
    check('own' in msg, msg)
    eq(code_row(c, code_id)['valid'], 1, 'code still valid')
    msg = call_refused(c, 'sp_create_access_code', other.user, r.vehicle, 'ENTRY', H(uid('code')), None, None)
    check('own' in msg, msg)


@test('R18 vehicle sold by hand (bypassing sp_transfer_vehicle), old row banned')
def _(c):
    r = registered(c)
    ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s,'test')", (r.vehicle,))
    ex(c, "UPDATE vehicles SET status='RETIRED' WHERE vehicle_id=%s", (r.vehicle,))
    buyer = person(c)
    new_vid = ex(c, "INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) "
                    "VALUES (%s,%s,%s,0x00,'x')", (MOTORCYCLE, buyer, r.plate))
    ex(c, "INSERT INTO permits (vehicle_id, valid_from) VALUES (%s,'2026-09-01')", (new_vid,))
    card = H(uid('card'))
    ex(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s,%s)", (buyer, card))
    gate(c, entry, MAIN_IN, r.plate, card=card, want='REJECTED', reason='BLACKLISTED')


@test('R19 sp_transfer_vehicle on a banned vehicle, or one on campus')
def _(c):
    a = admin(c)
    r = registered(c)
    code_id, _ = new_code(c, r, 'ENTRY')
    ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s,'test')", (r.vehicle,))
    check('blacklisted' in call_refused(c, 'sp_transfer_vehicle', a, r.vehicle, person(c), None), 'banned')
    eq(q1(c, "SELECT status FROM vehicles WHERE vehicle_id=%s", (r.vehicle,)), 'ACTIVE', 'not retired')
    eq(q1(c, "SELECT status FROM permits WHERE permit_id=%s", (r.permit,)), 'ACTIVE', 'permit untouched')
    eq(code_row(c, code_id)['valid'], 1, 'code untouched')
    r2 = registered(c)
    gate(c, entry, MAIN_IN, r2.plate, card=r2.card, want='ACCEPTED')
    check('on campus' in call_refused(c, 'sp_transfer_vehicle', a, r2.vehicle, person(c), None), 'on campus')
    eq(q1(c, "SELECT COUNT(*) FROM vehicles WHERE plate_hmac=%s", (r2.plate,)), 1, 'no new row')
    check('ADMIN' in call_refused(c, 'sp_transfer_vehicle', r2.user, r2.vehicle, person(c), None), 'role')


@test('R20 guest pass expires while on campus; exit with the pass')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    guest_pass(c, g, plate, valid_until='2026-12-21 11:00:00')
    _, _, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    set_now(c, '2026-12-21 12:00:00')
    gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    eq(alerts(c, 'EXPIRED_PASS', session=sid), 1, 'EXPIRED_PASS alert')


@test('R20b a REVOKED pass cannot be used to exit (guard override can)')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    pass_id, _ = guest_pass(c, g, plate)
    gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    ex(c, "UPDATE guest_passes SET status='REVOKED' WHERE guest_pass_id=%s", (pass_id,))
    gate(c, exit_, MAIN_OUT, plate, want='REJECTED', reason='PASS_INVALID')
    gate(c, override_exit, MAIN_OUT, plate, g, want='ACCEPTED')


@test('R21 expired EXIT code at exit; owner card still works')
def _(c):
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    _, tok = new_code(c, r, 'EXIT')
    set_now(c, '2026-12-21 11:30:00')
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CODE_EXPIRED')
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')


@test('R22 ENTRY code, then entry by card: code revoked when the session opened')
def _(c):
    r = registered(c)
    code_id, tok = new_code(c, r, 'ENTRY')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    check(code_row(c, code_id)['revoked'] is not None, 'revoked at open')
    set_now(c, '2026-12-21 10:20:00')
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='REJECTED', reason='CODE_REVOKED')


@test('R23 card of an INACTIVE person; SUSPENDED card; another person\'s card')
def _(c):
    r = registered(c)
    ex(c, "UPDATE persons SET status='INACTIVE' WHERE person_id=%s", (r.person,))
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='REJECTED', reason='CARD_INVALID')
    r2 = registered(c)
    ex(c, "UPDATE cards SET status='SUSPENDED' WHERE card_id=%s", (r2.card_id,))
    gate(c, entry, MAIN_IN, r2.plate, card=r2.card, want='REJECTED', reason='CARD_INVALID')
    r3 = registered(c); r4 = registered(c)
    gate(c, entry, MAIN_IN, r3.plate, card=r4.card, want='REJECTED', reason='CARD_INVALID')
    gate(c, entry, MAIN_IN, r3.plate, card=H(uid('nocard')), want='REJECTED', reason='UNKNOWN_CARD')
    gate(c, entry, MAIN_IN, r3.plate, want='REJECTED', reason='NO_CREDENTIAL')
    gate(c, entry, MAIN_IN, H(uid('noplate')), card=r3.card, want='REJECTED', reason='UNKNOWN_VEHICLE')
    gate(c, entry, MAIN_IN, None, card=r3.card, want='REJECTED', reason='UNKNOWN_VEHICLE')


@test('R23b owner INACTIVE: QR code and override refused at entry; a vehicle on campus can still leave')
def _(c):
    g = guard(c)
    r = registered(c)
    _, tok = new_code(c, r, 'ENTRY')
    ex(c, "UPDATE persons SET status='INACTIVE' WHERE person_id=%s", (r.person,))
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='REJECTED', reason='OWNER_INACTIVE')
    gate(c, override_entry, MAIN_IN, r.plate, g, want='REJECTED', reason='OWNER_INACTIVE')
    ex(c, "UPDATE persons SET status='ACTIVE' WHERE person_id=%s", (r.person,))
    gate(c, entry, MAIN_IN, r.plate, code=tok, want='ACCEPTED')      # the refusals did not use the code up
    _, out = new_code(c, r, 'EXIT')
    ex(c, "UPDATE persons SET status='INACTIVE' WHERE person_id=%s", (r.person,))
    gate(c, exit_, MAIN_OUT, r.plate, code=out, want='ACCEPTED')


@test('R24 guard tries to issue a guest pass for a banned plate')
def _(c):
    g = guard(c)
    plate = H(uid('plate'))
    _, vid = guest_pass(c, g, plate)
    ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s,'test')", (vid,))
    msg = call_refused(c, 'sp_issue_guest_pass', g, plate, b'\x00', 'x', CAR, VISITOR, 'V', None,
                       '2026-12-21 18:00:00', None, None)
    check('blacklisted' in msg, msg)


@test('R25 banned vehicle already on campus goes to an OUT lane')
def _(c):
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s,'test')", (r.vehicle,))
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')


@test('R26 owner revokes a code while the vehicle is on campus')
def _(c):
    r = registered(c)
    _, _, sid, _ = gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    code_id, tok = new_code(c, r, 'EXIT')
    eq(call(c, 'sp_revoke_access_code', r.user, code_id, None)[2], 1, 'revoked')
    eq(session_row(c, sid)['exit_time'], None, 'session stays open')
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CODE_REVOKED')


@test('R28 code rules: ENTRY code on campus / EXIT code off campus refused; new code replaces old')
def _(c):
    r = registered(c)
    check('EXIT code' in call_refused(c, 'sp_create_access_code', r.user, r.vehicle, 'EXIT', H(uid('c')), None, None),
          'EXIT off campus')
    old_id, old_tok = new_code(c, r, 'ENTRY')
    new_id, new_tok = new_code(c, r, 'ENTRY')
    check(code_row(c, old_id)['revoked'] is not None, 'old code revoked by the new one')
    eq(code_row(c, new_id)['valid'], 1, 'new code valid')
    gate(c, entry, MAIN_IN, r.plate, code=old_tok, want='REJECTED', reason='CODE_REVOKED')
    gate(c, entry, MAIN_IN, r.plate, code=new_tok, want='ACCEPTED')
    check('ENTRY code' in call_refused(c, 'sp_create_access_code', r.user, r.vehicle, 'ENTRY', H(uid('c')), None, None),
          'ENTRY on campus')
    _, exit_tok = new_code(c, r, 'EXIT')
    gate(c, entry, MAIN_IN, r.plate, code=exit_tok, want='REJECTED', reason='DUPLICATE_ENTRY')
    gate(c, exit_, MAIN_OUT, r.plate, code=new_tok, want='REJECTED', reason='CODE_WRONG_TYPE')
    gate(c, exit_, MAIN_OUT, r.plate, code=exit_tok, want='ACCEPTED')
    gate(c, exit_, MAIN_OUT, r.plate, code=exit_tok, want='REJECTED', reason='NO_OPEN_SESSION')


@test('R29 permit issue: overlap refused, renewal at valid_until allowed, ownerless refused')
def _(c):
    a = admin(c)
    r = registered(c, with_permit=False)
    p1 = call(c, 'sp_issue_permit', a, r.vehicle, '2026-09-01', '2027-01-01', None)[4]
    check(p1, 'issued')
    check('overlaps' in call_refused(c, 'sp_issue_permit', a, r.vehicle, '2026-12-01', '2027-06-01', None), 'overlap')
    check(call(c, 'sp_issue_permit', a, r.vehicle, '2027-01-01', '2027-12-31', None)[4], 'renewal')
    eq(q1(c, "SELECT COUNT(*) FROM audit_logs WHERE table_name='permits' AND record_id=%s", (p1,)), 1, 'audited')
    g = guard(c)
    _, vid = guest_pass(c, g, H(uid('plate')))
    check('no owner' in call_refused(c, 'sp_issue_permit', a, vid, None, None, None), 'ownerless')
    check('ADMIN' in call_refused(c, 'sp_issue_permit', g, r.vehicle, None, None, None), 'role')


@test('R30 EXIT code older than the session (defence in depth: written outside the procedures)')
def _(c):
    r = registered(c)
    set_now(c, '2026-12-21 10:30:00')
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    tok = H(uid('code'))
    ex(c, "INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at) "
          "VALUES (%s,'EXIT',%s,'2026-12-21 10:29:59.999','2026-12-21 11:29:59.999')", (r.vehicle, tok))
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CREDENTIAL_MISMATCH')


@test('R31 permit used at entry revoked and replaced while on campus: EXIT code refused')
def _(c):
    r, a, g = registered(c), admin(c), guard(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    call(c, 'sp_set_permit_status', a, r.permit, 'REVOKED')
    set_now(c, '2026-12-21 10:15:00')
    check(call(c, 'sp_issue_permit', a, r.vehicle, None, None, None)[4], 'replacement permit issued')
    msg = call_refused(c, 'sp_create_access_code', r.user, r.vehicle, 'EXIT', H(uid('code')), None, None)
    check('used at entry' in msg, msg)
    eq(q1(c, "SELECT COUNT(*) FROM access_codes WHERE vehicle_id=%s", (r.vehicle,)), 0, 'no code issued')
    gate(c, exit_, MAIN_OUT, r.plate, card=r.card, want='REJECTED', reason='PERMIT_INVALID')
    gate(c, override_exit, MAIN_OUT, r.plate, g, want='ACCEPTED')        # the way out


def owner_code_state(c, r, code_id):
    """The state sp_owner_codes shows the owner for one code."""
    set_actor(c, r.user)
    try:
        cur = c.cursor()
        cur.callproc('sp_owner_codes', (r.user,))
        rows = [dict(zip(rs.column_names, row)) for rs in cur.stored_results() for row in rs.fetchall()]
        cur.close()
    finally:
        c.rollback()
        set_actor(c, None)
    return {row['code_id']: row['state'] for row in rows}[code_id]


@test('R32 expired code revoked later (cleanup event, new code): EXPIRED at the gate and for the owner')
def _(c):
    r = registered(c)
    old_id, old = new_code(c, r, 'ENTRY')                    # expires 11:00
    set_now(c, '2026-12-21 11:10:00')
    new_id, new = new_code(c, r, 'ENTRY')                    # revokes the old one after it expired
    eq(owner_code_state(c, r, old_id), 'EXPIRED', 'owner sees the replaced expired code')
    gate(c, entry, MAIN_IN, r.plate, code=old, want='REJECTED', reason='CODE_EXPIRED')
    call(c, 'sp_revoke_access_code', r.user, new_id, None)   # revoked while still valid
    set_now(c, '2026-12-21 12:30:00')                        # REVOKED also after its expiry time
    eq(owner_code_state(c, r, new_id), 'REVOKED', 'owner sees the cancelled code')
    gate(c, entry, MAIN_IN, r.plate, code=new, want='REJECTED', reason='CODE_REVOKED')

    set_now(c, DAY)
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    code_id, tok = new_code(c, r, 'EXIT')
    set_now(c, '2026-12-21 11:05:00')
    call(c, 'sp_job_revoke_expired_codes')                   # the cleanup event
    check(code_row(c, code_id)['revoked'] is not None, 'the job revoked the expired code')
    gate(c, exit_, MAIN_OUT, r.plate, code=tok, want='REJECTED', reason='CODE_EXPIRED')
    eq(owner_code_state(c, r, code_id), 'EXPIRED', 'owner sees the code the event revoked')


# =====================================================================
# Queries and time-dependent behaviour that goes through sp_entry
# =====================================================================

@test('Q1 + Q2 guest sessions stay out of the new owner history; per-type stats keep VISITOR / DELIVERY')
def _(c):
    g = guard(c); a = admin(c)
    plate = H(uid('plate'))
    _, vid = guest_pass(c, g, plate, ptype=VISITOR)
    gate(c, entry, MAIN_IN, plate, want='ACCEPTED'); gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    guest_pass(c, g, plate, ptype=DELIVERY)
    gate(c, entry, MAIN_IN, plate, want='ACCEPTED'); gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    b = person(c, STUDENT)
    call(c, 'sp_assign_owner', a, vid, b)
    history = ("SELECT COUNT(*) FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id "
               "WHERE v.owner_person_id = %s AND s.permit_id IS NOT NULL")
    eq(q1(c, history, (b,)), 0, 'Q1 owner sees none of the guest sessions')
    eq(q(c, "SELECT applied_person_type_id FROM parking_sessions WHERE vehicle_id=%s ORDER BY session_id", (vid,)),
       [(VISITOR,), (DELIVERY,)], 'Q2 snapshot types kept')


@test('T1 dwell limit changed while a delivery is on campus: the old session keeps its 30 minutes')
def _(c):
    g, first, second = guard(c), H(uid('plate')), H(uid('plate'))
    guest_pass(c, g, first, ptype=DELIVERY); guest_pass(c, g, second, ptype=DELIVERY)
    _, _, old, _ = gate(c, entry, MAIN_IN, first, want='ACCEPTED')                    # 10:00, limit 30
    p3 = session_row(c, old)['policy']
    try:                                                     # a used policy is frozen ...
        ex(c, "UPDATE access_policies SET max_dwell_minutes = 60 WHERE policy_id = %s", (p3,))
        raise Fail('a policy already used was edited')
    except mysql.connector.Error as e:
        c.rollback(); check('used by sessions' in e.msg, e.msg)
    ex(c, "UPDATE access_policies SET status = 'INACTIVE' WHERE policy_id = %s", (p3,))  # ... so replace it
    new = ex(c, "INSERT INTO access_policies (person_type_id, action, priority, max_dwell_minutes) "
                "VALUES (%s,'ALLOW',10,60)", (DELIVERY,))
    try:
        _, _, late, _ = gate(c, entry, MAIN_IN, second, want='ACCEPTED')              # 10:00, limit 60
        for t, want in (('10:30:00', (0, 0)), ('10:40:00', (1, 0)), ('11:00:01', (1, 1))):
            set_now(c, '2026-12-21 ' + t)
            call(c, 'sp_job_session_alerts')
            eq((alerts(c, 'OVERSTAY', session=old), alerts(c, 'OVERSTAY', session=late)), want, f'OVERSTAY at {t}')
    finally:
        ex(c, "UPDATE access_policies SET status = 'INACTIVE' WHERE policy_id = %s", (new,))
        ex(c, "UPDATE access_policies SET status = 'ACTIVE' WHERE policy_id = %s", (p3,))


@test('T2 the job runs again, also after the alert is resolved: still one OVERSTAY per session')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    guest_pass(c, g, plate, ptype=DELIVERY)
    _, _, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    set_now(c, '2026-12-21 10:31:00')
    call(c, 'sp_job_session_alerts'); call(c, 'sp_job_session_alerts')
    eq(alerts(c, 'OVERSTAY', session=sid), 1, 'two runs')
    call(c, 'sp_resolve_alert', g, q1(c, "SELECT alert_id FROM alerts WHERE session_id = %s", (sid,)))
    set_now(c, '2026-12-21 10:32:00')
    call(c, 'sp_job_session_alerts')
    eq((alerts(c, 'OVERSTAY', session=sid), alerts(c, 'OVERSTAY', session=sid, unresolved=True)), (1, 0),
       'resolved, then a third run')


@test('T3 pass expires on campus: one EXPIRED_PASS from the job, the exit is accepted and adds none')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    guest_pass(c, g, plate, valid_until='2026-12-21 12:00:00')
    _, _, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    for t, want in (('11:59:59', 0), ('12:00:00', 1)):
        set_now(c, '2026-12-21 ' + t)
        call(c, 'sp_job_session_alerts')
        eq(alerts(c, 'EXPIRED_PASS', session=sid), want, f'EXPIRED_PASS at {t}')
    set_now(c, '2026-12-21 12:05:00')
    gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')
    call(c, 'sp_job_session_alerts')
    eq(alerts(c, 'EXPIRED_PASS', session=sid), 1, 'still one after the exit')


@test('T4 policy window crossing midnight at the side gate (22:00-06:00)')
def _(c):
    for t, want in (('2026-12-21 21:59:59', 'ACCEPTED'), ('2026-12-21 22:00:00', 'POLICY_DENY'),
                    ('2026-12-21 23:59:00', 'POLICY_DENY'), ('2026-12-22 00:00:00', 'POLICY_DENY'),
                    ('2026-12-22 05:59:00', 'POLICY_DENY'), ('2026-12-22 06:00:00', 'ACCEPTED')):
        r = registered(c)
        set_now(c, t)
        res, rr, _ = entry(c, SIDE_IN, r.plate, card=r.card)
        eq(rr or res, want, f'side gate at {t}')


@test('T5 two ALLOW policies, same priority: the more specific one wins')
def _(c):
    pid = ex(c, "INSERT INTO access_policies (person_type_id, vehicle_type_id, gate_id, action, priority, "
                "max_dwell_minutes) VALUES (%s,%s,1,'ALLOW',10,60)", (DELIVERY, MOTORCYCLE))
    try:
        g = guard(c)
        moto = H(uid('plate')); car = H(uid('plate'))
        guest_pass(c, g, moto, ptype=DELIVERY, vtype=MOTORCYCLE)
        guest_pass(c, g, car, ptype=DELIVERY, vtype=CAR)
        _, _, s1 = entry(c, MAIN_IN, moto)
        _, _, s2 = entry(c, MAIN_IN, car)
        eq((session_row(c, s1)['policy'], session_row(c, s1)['dwell']), (pid, 60), 'motorcycle at gate A: 60 min')
        eq(session_row(c, s2)['dwell'], 30, 'car at gate A: 30 min')
    finally:
        ex(c, "UPDATE access_policies SET status='INACTIVE' WHERE policy_id=%s", (pid,))


@test('T6 person type change does not rewrite the session snapshot')
def _(c):
    r = registered(c, ptype=STUDENT)
    _, _, sid, _ = gate(c, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    ex(c, "UPDATE persons SET person_type_id=%s WHERE person_id=%s", (FACULTY_STAFF, r.person))
    eq(session_row(c, sid)['ptype'], STUDENT, 'still STUDENT')


@test('X1 procedures work with autocommit on and inside a caller transaction')
def _(c):
    r = registered(c)
    c2 = connect(); c2.autocommit = True
    res, rr, sid = entry(c2, MAIN_IN, r.plate, card=r.card)
    eq(res, 'ACCEPTED', 'autocommit on')
    c3 = connect()
    cur = c3.cursor(); cur.execute("SELECT COUNT(*) FROM gates"); cur.fetchall(); cur.close()   # open a transaction
    res, rr, _ = exit_(c3, MAIN_OUT, r.plate, card=r.card)
    eq(res, 'ACCEPTED', 'caller transaction already open')
    c2.close(); c3.close()


@test('P6b same request_id with different content -> REQUEST_CONFLICT, nothing written')
def _(c):
    r, other, g = registered(c), registered(c), guard(c)
    rid = uid('req')
    first = entry(c, MAIN_IN, r.plate, card=r.card, rid=rid)
    eq(first[0], 'ACCEPTED', 'first accepted')
    events = q1(c, "SELECT COUNT(*) FROM gate_events")
    conflicts = [entry(c, MAIN_IN, other.plate, card=other.card, rid=rid),   # another vehicle
                 entry(c, SIDE_IN, r.plate, card=r.card, rid=rid),           # another lane
                 entry(c, MAIN_IN, r.plate, rid=rid),                        # no card this time
                 exit_(c, MAIN_OUT, r.plate, card=r.card, rid=rid),          # exit with the entry's id
                 override_entry(c, MAIN_IN, r.plate, g, rid=rid)]            # override with the same id
    for res in conflicts:
        eq(res, ('REJECTED', 'REQUEST_CONFLICT', None), 'conflict')
    eq(q1(c, "SELECT COUNT(*) FROM gate_events"), events, 'no event written for a conflict')
    eq(q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s", (other.vehicle,)), 0,
       'the other vehicle did not get in')
    eq(entry(c, MAIN_IN, r.plate, card=r.card, rid=rid), first, 'the identical retry still replays')


@test('X2 time = arrival of the request: an exit that arrived before the entry committed ends at entry_time')
def _(c):
    r = registered(c)
    late, early = connect('2026-12-21 10:00:01'), connect('2026-12-21 10:00:00')
    _, _, sid, _ = gate(late, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    gate(early, exit_, MAIN_OUT, r.plate, card=r.card, want='ACCEPTED')
    eq(q1(c, "SELECT exit_time = entry_time FROM parking_sessions WHERE session_id=%s", (sid,)), 1, 'zero-length session')
    eq(q1(c, "SELECT event_time = '2026-12-21 10:00:00' FROM gate_events WHERE session_id=%s AND direction='OUT'",
          (sid,)), 1, 'the log keeps the time of the request')
    late.close(); early.close()


@test('X4 EXIT code requested before the entry committed: not older than its session, so it works')
def _(c):
    r = registered(c)
    late, early = connect('2026-12-21 10:00:01'), connect('2026-12-21 10:00:00')
    _, _, sid, _ = gate(late, entry, MAIN_IN, r.plate, card=r.card, want='ACCEPTED')
    code_id, tok = new_code(early, r, 'EXIT')
    eq(q1(c, "SELECT a.created_at = s.entry_time AND a.expires_at = a.created_at + INTERVAL 1 HOUR "
             "FROM access_codes a JOIN parking_sessions s ON s.session_id=%s WHERE a.code_id=%s", (sid, code_id)),
       1, 'created_at = entry_time')
    set_now(late, '2026-12-21 10:05:00')
    gate(late, exit_, MAIN_OUT, r.plate, code=tok, want='ACCEPTED')
    late.close(); early.close()


@test('X3 overstay starts right after the limit (30:00 no, 30:01 yes), same rule in both views')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    guest_pass(c, g, plate, ptype=DELIVERY)
    _, _, sid, _ = gate(c, entry, MAIN_IN, plate, want='ACCEPTED')
    for t, want in (('10:30:00', 0), ('10:30:01', 1)):
        set_now(c, '2026-12-21 ' + t)
        eq(q1(c, "SELECT overstaying FROM v_guard_open_sessions WHERE session_id=%s", (sid,)), want, f'guard view {t}')
        eq(q1(c, "SELECT overstayed FROM v_an_sessions WHERE session_id=%s", (sid,)), want, f'analyst view {t}')
    gate(c, exit_, MAIN_OUT, plate, want='ACCEPTED')                 # at 30:01
    set_now(c, '2026-12-21 12:00:00')
    eq(q1(c, "SELECT overstayed FROM v_an_sessions WHERE session_id=%s", (sid,)), 1, 'closed session')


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
    broken = broken_invariants(c)
    for b in broken:
        failures.append('invariant: ' + b); print('FAIL | invariant:', b)
    if not broken:
        print('PASS | all invariants hold over every row written by the tests')
    print(f'{len(TESTS) + 1 - len(failures)} passed, {len(failures)} failed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
