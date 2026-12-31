"""Tests for the admin procedures added for FR10 and alert handling:
sp_register_vehicle, sp_set_permit_status, sp_lift_blacklist, sp_resolve_alert.

Run on a fresh database (schema, seed, procedures, triggers), or after test_procedures.py:
  python3 test_admin_procs.py
"""
import json
from sec_testlib import *

suite = Suite()
test = suite.test


def register(c, adm, owner, plate, vtype=CAR, masked='30A-***45'):
    return call(c, 'sp_register_vehicle', adm, owner, vtype, plate, b'\x01enc', masked, None)[6]


def audit_rows(c, table, record_id):
    return q(c, "SELECT changed_by, action, old_value, new_value FROM audit_logs "
                "WHERE table_name = %s AND record_id = %s ORDER BY audit_id", (table, record_id))


def gate(c, fn, lane, plate, want, reason=None, **kw):
    res, why, sid = fn(c, lane, plate, **kw)
    eq((res, why), (want, reason), f'{fn.__name__} result')
    return sid


# ---------------------------------------------------------------- register

@test('V1 register a vehicle with an owner; audited without plate HMAC / ciphertext')
def _(c):
    adm, owner = admin(c), person(c)
    plate = H(uid('plate'))
    vid = register(c, adm, owner, plate)
    eq(q(c, "SELECT owner_person_id, status, plate_hmac FROM vehicles WHERE vehicle_id = %s", (vid,)),
       [(owner, 'ACTIVE', bytearray(plate))], 'vehicle row')
    rows = audit_rows(c, 'vehicles', vid)
    eq([(r[0], r[1]) for r in rows], [(adm, 'INSERT')], 'audit row')
    new = json.loads(rows[0][3])
    eq((new['owner_person_id'], new['plate_masked']), (owner, '30A-***45'), 'audit content')
    check('plate_hmac' not in rows[0][3] and 'plate_enc' not in rows[0][3], 'no plate secrets in audit')


@test('V2 the registered vehicle can get a permit and enter with the owner card')
def _(c):
    adm = admin(c)
    owner = person(c)
    plate = H(uid('plate'))
    vid = register(c, adm, owner, plate)
    call(c, 'sp_issue_permit', adm, vid, '2026-12-01', None, None)
    card = H(uid('card'))
    ex(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s, %s)", (owner, card))
    gate(c, entry, MAIN_IN, plate, 'ACCEPTED', card=card)


@test('V3 register refused: plate ACTIVE (owned or guest), bad owner, bad type, missing data, non-admin')
def _(c):
    adm, g = admin(c), guard(c)
    r = registered(c)
    check('already ACTIVE' in refused_call(c, 'sp_register_vehicle', adm, person(c), CAR, r.plate, b'x', 'm', None), 'owned plate')
    gplate = H(uid('plate'))
    guest_pass(c, g, gplate)
    check('sp_assign_owner' in refused_call(c, 'sp_register_vehicle', adm, person(c), CAR, gplate, b'x', 'm', None), 'guest plate')
    p = H(uid('plate'))
    for owner in (person(c, status='INACTIVE'), 999999):
        check('owner not found' in refused_call(c, 'sp_register_vehicle', adm, owner, CAR, p, b'x', 'm', None), f'owner {owner}')
    check('unknown vehicle type' in refused_call(c, 'sp_register_vehicle', adm, person(c), 99, p, b'x', 'm', None), 'type')
    check('required' in refused_call(c, 'sp_register_vehicle', adm, person(c), CAR, p, None, 'm', None), 'no enc')
    check('not an active ADMIN' in refused_call(c, 'sp_register_vehicle', g, person(c), CAR, p, b'x', 'm', None), 'guard')
    eq(q1(c, "SELECT COUNT(*) FROM vehicles WHERE plate_hmac = %s", (p,)), 0, 'nothing written')


@test('V4 register refused for a banned plate (ban on a RETIRED row of the same plate)')
def _(c):
    adm = admin(c)
    r = registered(c)
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'test', '2026-12-01')", (r.vehicle,))
    ex(c, "UPDATE vehicles SET status = 'RETIRED' WHERE vehicle_id = %s", (r.vehicle,))   # sale outside the procedure
    check('blacklisted' in refused_call(c, 'sp_register_vehicle', adm, person(c), CAR, r.plate, b'x', 'm', None), 'banned')


@test('V5 two admins register the same plate at the same instant: exactly one row')
def _(c):
    adm1, adm2, o1, o2 = admin(c), admin(c), person(c), person(c)
    for _round in range(10):
        plate = H(uid('plate'))
        out = race(lambda k: register(k, adm1, o1, plate), lambda k: register(k, adm2, o2, plate))
        ok = [o for o in out if isinstance(o, int)]
        eq(len(ok), 1, f'successful registrations {out}')
        eq(q1(c, "SELECT COUNT(*) FROM vehicles WHERE plate_hmac = %s", (plate,)), 1, 'rows')


@test('V6 assign owner refused while the guest plate is banned; allowed once the ban is lifted')
def _(c):
    adm, g, owner, plate = admin(c), guard(c), person(c), H(uid('plate'))
    gp, vid = guest_pass(c, g, plate)
    ban = ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'test', '2026-12-01')", (vid,))
    check('blacklisted' in refused_call(c, 'sp_assign_owner', adm, vid, owner), 'banned')
    eq(q1(c, "SELECT owner_person_id FROM vehicles WHERE vehicle_id = %s", (vid,)), None, 'owner unchanged')
    eq(q1(c, "SELECT status FROM guest_passes WHERE guest_pass_id = %s", (gp,)), 'ACTIVE', 'pass unchanged')
    call(c, 'sp_lift_blacklist', adm, ban, None)
    call(c, 'sp_assign_owner', adm, vid, owner)
    eq(q1(c, "SELECT owner_person_id FROM vehicles WHERE vehicle_id = %s", (vid,)), owner, 'owner after lift')


# ---------------------------------------------------------------- permit status

@test('P1 suspend -> entry refused (PERMIT_INVALID); reactivate -> accepted; audited old/new')
def _(c):
    adm = admin(c)
    r = registered(c)
    call(c, 'sp_set_permit_status', adm, r.permit, 'SUSPENDED')
    gate(c, entry, MAIN_IN, r.plate, 'REJECTED', 'PERMIT_INVALID', card=r.card)
    call(c, 'sp_set_permit_status', adm, r.permit, 'ACTIVE')
    gate(c, entry, MAIN_IN, r.plate, 'ACCEPTED', card=r.card)
    rows = audit_rows(c, 'permits', r.permit)
    eq([(x[0], json.loads(x[2])['status'], json.loads(x[3])['status']) for x in rows],
       [(adm, 'ACTIVE', 'SUSPENDED'), (adm, 'SUSPENDED', 'ACTIVE')], 'audit')


@test('P2 permit suspended while on campus: card exit refused (ERD), guard override lets it out')
def _(c):
    adm, g = admin(c), guard(c)
    r = registered(c)
    gate(c, entry, MAIN_IN, r.plate, 'ACCEPTED', card=r.card)
    call(c, 'sp_set_permit_status', adm, r.permit, 'SUSPENDED')
    gate(c, exit_, MAIN_OUT, r.plate, 'REJECTED', 'PERMIT_INVALID', card=r.card)
    res, why, _sid = override_exit(c, MAIN_OUT, r.plate, g)
    eq((res, why), ('ACCEPTED', None), 'override exit')


@test('P3 REVOKED is final; a new permit can then be issued for the same period')
def _(c):
    adm = admin(c)
    r = registered(c)
    call(c, 'sp_set_permit_status', adm, r.permit, 'REVOKED')
    for st in ('ACTIVE', 'SUSPENDED'):
        check('final' in refused_call(c, 'sp_set_permit_status', adm, r.permit, st), st)
    new = call(c, 'sp_issue_permit', adm, r.vehicle, '2026-09-01', None, None)[4]
    check(new and new != r.permit, 'new permit issued')
    gate(c, entry, MAIN_IN, r.plate, 'ACCEPTED', card=r.card)


@test('P4 permit status refused: same status, bad status, unknown permit, non-admin')
def _(c):
    adm, g = admin(c), guard(c)
    r = registered(c)
    check('already has this status' in refused_call(c, 'sp_set_permit_status', adm, r.permit, 'ACTIVE'), 'same')
    check('must be ACTIVE' in refused_call(c, 'sp_set_permit_status', adm, r.permit, 'EXPIRED'), 'bad status')
    check('not found' in refused_call(c, 'sp_set_permit_status', adm, 999999, 'SUSPENDED'), 'unknown')
    check('not an active ADMIN' in refused_call(c, 'sp_set_permit_status', g, r.permit, 'SUSPENDED'), 'guard')
    eq(q1(c, "SELECT status FROM permits WHERE permit_id = %s", (r.permit,)), 'ACTIVE', 'unchanged')


@test('P5 a sale audits every permit it revokes, with the old status and the admin')
def _(c):
    adm = admin(c)
    r = registered(c, permit_until='2027-01-01')
    second = call(c, 'sp_issue_permit', adm, r.vehicle, '2027-01-01', None, None)[4]
    call(c, 'sp_set_permit_status', adm, second, 'SUSPENDED')
    call(c, 'sp_transfer_vehicle', adm, r.vehicle, person(c), None)
    for permit, old in ((r.permit, 'ACTIVE'), (second, 'SUSPENDED')):
        last = audit_rows(c, 'permits', permit)[-1]
        eq((last[0], last[1], json.loads(last[2]), json.loads(last[3])),
           (adm, 'UPDATE', {'status': old}, {'status': 'REVOKED', 'cause': 'vehicle_transfer'}), f'permit {permit}')


# ---------------------------------------------------------------- lift ban

def ban(c, vehicle, valid_from=None):
    if valid_from is None:
        return ex(c, "INSERT INTO blacklist (vehicle_id, reason) VALUES (%s, 'test')", (vehicle,))
    return ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'test', %s)",
              (vehicle, valid_from))


@test('B1 lift a ban in force -> ENDED at now; the row stays; the vehicle can enter again')
def _(c):
    adm = admin(c)
    r = registered(c)
    b = ban(c, r.vehicle, '2026-12-01')
    gate(c, entry, MAIN_IN, r.plate, 'REJECTED', 'BLACKLISTED', card=r.card)
    eq(call(c, 'sp_lift_blacklist', adm, b, None)[2], 'ENDED', 'action')
    eq(q1(c, "SELECT valid_until FROM blacklist WHERE blacklist_id = %s", (b,)).strftime('%F %T'), DAY, 'ended now')
    gate(c, entry, MAIN_IN, r.plate, 'ACCEPTED', card=r.card)
    eq([x[0:2] for x in audit_rows(c, 'blacklist', b)][-1], (adm, 'UPDATE'), 'audited by the admin')


@test('B2 lift a ban that starts later -> DELETED, audited with the old row')
def _(c):
    adm = admin(c)
    r = registered(c)
    b = ban(c, r.vehicle, '2027-01-01')
    eq(call(c, 'sp_lift_blacklist', adm, b, None)[2], 'DELETED', 'action')
    eq(q1(c, "SELECT COUNT(*) FROM blacklist WHERE blacklist_id = %s", (b,)), 0, 'row gone')
    last = audit_rows(c, 'blacklist', b)[-1]
    eq((last[0], last[1], json.loads(last[2])['valid_from']), (adm, 'DELETE', '2027-01-01 00:00:00.000000'), 'audit')


@test('B3 lift a ban created in the same second -> DELETED, no CHECK violation')
def _(c):
    adm = admin(c)
    r = registered(c)
    b = ban(c, r.vehicle)                         # valid_from = NOW()
    eq(call(c, 'sp_lift_blacklist', adm, b, None)[2], 'DELETED', 'action')


@test('B4 lift refused: ban already over, unknown ban, non-admin')
def _(c):
    adm, g = admin(c), guard(c)
    r = registered(c)
    b = ban(c, r.vehicle, '2026-12-01')
    call(c, 'sp_lift_blacklist', adm, b, None)
    check('already over' in refused_call(c, 'sp_lift_blacklist', adm, b, None), 'over')
    check('not found' in refused_call(c, 'sp_lift_blacklist', adm, 999999, None), 'unknown')
    b2 = ban(c, r.vehicle, '2026-12-02')
    check('not an active ADMIN' in refused_call(c, 'sp_lift_blacklist', g, b2, None), 'guard')


# ---------------------------------------------------------------- alerts

@test('A1 guard resolves an alert once; owner refused; admin resolves another')
def _(c):
    adm, g = admin(c), guard(c)
    alerts = []
    for _i in range(2):
        r = registered(c)
        ban(c, r.vehicle, '2026-12-01')
        gate(c, entry, MAIN_IN, r.plate, 'REJECTED', 'BLACKLISTED', card=r.card)
        alerts.append(q1(c, "SELECT MAX(a.alert_id) FROM alerts a JOIN gate_events e ON e.event_id = a.event_id "
                            "WHERE e.vehicle_id = %s AND a.alert_type = 'BLACKLIST_HIT'", (r.vehicle,)))
    own = user(c, person(c), 'OWNER')
    check('GUARD or ADMIN' in refused_call(c, 'sp_resolve_alert', own, alerts[0]), 'owner')
    call(c, 'sp_resolve_alert', g, alerts[0])
    check('already resolved' in refused_call(c, 'sp_resolve_alert', adm, alerts[0]), 'twice')
    call(c, 'sp_resolve_alert', adm, alerts[1])
    eq(q(c, "SELECT resolved_by FROM alerts WHERE alert_id IN (%s, %s) ORDER BY alert_id", tuple(alerts)),
       [(g,), (adm,)], 'resolvers')
    check('not found' in refused_call(c, 'sp_resolve_alert', g, 99999999), 'unknown')


# ---------------------------------------------------------------- guest pass: limit and cancel

@test('N1 guest pass: 7 days is the longest')
def _(c):
    g = guard(c)
    check(guest_pass(c, g, H(uid('plate')), valid_until='2026-12-28 10:00:00')[0], '7 days')
    check('7 days' in refused_call(c, 'sp_issue_guest_pass', g, H(uid('plate')), b'x', 'm', CAR, VISITOR, 'V', None,
                                   '2026-12-28 10:00:01', None, None), 'longer')


@test('N2 cancel an unused pass: entry refused, audited with the guard; not twice, not by others')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    pid, _vid = guest_pass(c, g, plate)
    check('not an active GUARD' in refused_call(c, 'sp_cancel_guest_pass', admin(c), pid), 'admin')
    call(c, 'sp_cancel_guest_pass', g, pid)
    eq(entry(c, MAIN_IN, plate)[0], 'REJECTED', 'entry')
    eq([(r[0], r[1]) for r in audit_rows(c, 'guest_passes', pid)], [(g, 'UPDATE')], 'audit')
    check('already cancelled' in refused_call(c, 'sp_cancel_guest_pass', g, pid), 'twice')
    check('not found' in refused_call(c, 'sp_cancel_guest_pass', g, 99999999), 'unknown')
    guest_pass(c, g, plate)
    gate(c, entry, MAIN_IN, plate, 'ACCEPTED')


@test('N3 a used pass cannot be cancelled and the vehicle still leaves')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    pid, _vid = guest_pass(c, g, plate)
    gate(c, entry, MAIN_IN, plate, 'ACCEPTED')
    check('already used' in refused_call(c, 'sp_cancel_guest_pass', g, pid), 'inside')
    gate(c, exit_, MAIN_OUT, plate, 'ACCEPTED')


@test('N4 cancel and entry at the same instant: exactly one wins')
def _(c):
    g = guard(c)
    for _round in range(20):
        plate = H(uid('plate'))
        pid, _vid = guest_pass(c, g, plate)
        a, b = race(lambda k: call(k, 'sp_cancel_guest_pass', g, pid), lambda k: entry(k, MAIN_IN, plate))
        cancelled, entered = a[0] != 'refused', b[0] == 'ACCEPTED'
        check(a[0] != 'error' and b[0] != 'error', f'{a} {b}')
        check(cancelled != entered, f'{a} {b}')


if __name__ == '__main__':
    suite.run([INVARIANT_CHECK])
