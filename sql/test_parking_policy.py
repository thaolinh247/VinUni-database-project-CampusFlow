"""Tests for the parking policy of 4 January 2027 (parking_policy_phase_b.sql), run through the
procedures with the clock moved past that date.

Run on a fresh database (see fresh() in run_all_tests.sh):
  python3 test_parking_policy.py
"""
from sec_testlib import *

suite = Suite()
test = suite.test
FILED, PLAN_IN, PLAN_OUT = '2027-01-05 09:00:00', '2027-01-06 08:00:00', '2027-01-08 18:00:00'


def area(c, kind):
    return q1(c, "SELECT area_id FROM parking_areas WHERE area_type = %s", (kind,))


def file_stay(c, g, plate, start=PLAN_IN, end=PLAN_OUT, at=FILED):
    set_now(c, at)
    return call(c, 'sp_register_long_stay', g, plate, start, end, None)[4]


def enter(c, g, plate, at):
    set_now(c, at)
    res, why, sid = override_entry(c, MAIN_IN, plate, g)
    eq((res, why), ('ACCEPTED', None), 'entry')
    return sid


def fines(c, sid, at):
    set_now(c, at)
    call(c, 'sp_job_parking_violations')
    return q1(c, "SELECT COUNT(*) FROM parking_violations WHERE session_id = %s "
                 "AND violation_type = 'UNREGISTERED_OVERSTAY'", (sid,))


def linked(c, reg):
    return q1(c, "SELECT session_id FROM parking_registrations WHERE registration_id = %s", (reg,))


@test('K1 vehicle details: admin sets them; a guard only for guest vehicles')
def _(c):
    adm, g, r = admin(c), guard(c), registered(c, vtype=CAR)
    call(c, 'sp_set_vehicle_policy', adm, r.vehicle, True, 'TAXI', 'LFP', 'CCS2')
    eq(q(c, "SELECT is_electric, campus_service FROM vehicles WHERE vehicle_id = %s", (r.vehicle,)), [(1, 'TAXI')], 'row')
    check('guest vehicles only' in refused_call(c, 'sp_set_vehicle_policy', g, r.vehicle, False, 'NONE', None, None), 'guard')
    _pid, vid = guest_pass(c, g, H(uid('plate')))
    call(c, 'sp_set_vehicle_policy', g, vid, True, 'NONE', 'LFP', 'CCS2')
    eq(q1(c, "SELECT is_electric FROM vehicles WHERE vehicle_id = %s", (vid,)), 1, 'guest vehicle')


@test('K2 parking area: the right kind is stored, the wrong kind refused')
def _(c):
    g, r = guard(c), registered(c)
    sid = enter(c, g, r.plate, PLAN_IN)
    call(c, 'sp_set_parking_area', g, sid, area(c, 'MOTORCYCLE'))
    eq(q1(c, "SELECT COUNT(*) FROM parking_area_assignments WHERE session_id = %s", (sid,)), 1, 'stored')
    for kind in ('CAR', 'EV', 'DORMITORY'):
        refused_call(c, 'sp_set_parking_area', g, sid, area(c, kind))


@test('K3 improper parking: each report is one fee (motorbike 50,000, car 120,000); one owner notice')
def _(c):
    g = guard(c)
    for vtype, fee in ((MOTORCYCLE, 50000), (CAR, 120000)):
        sid = enter(c, g, registered(c, vtype=vtype).plate, PLAN_IN)
        ids = [call(c, 'sp_record_improper_parking', g, sid, 'blocks a lane', None)[3] for _i in range(2)]
        eq(q(c, "SELECT period_no, fee_vnd FROM parking_violations WHERE session_id = %s ORDER BY 1", (sid,)),
           [(1, fee), (2, fee)], 'fees')
        call(c, 'sp_notify_parking_violation', g, ids[0])
        check('already been notified' in refused_call(c, 'sp_notify_parking_violation', g, ids[0]), 'second notice')


@test('K4 unregistered stay: no fee at 24 h, one per started 24 h after it, no duplicates')
def _(c):
    g = guard(c)
    sid = enter(c, g, registered(c).plate, '2027-01-06 08:00:00')
    for at, n in (('2027-01-07 08:00:00', 0), ('2027-01-07 08:01:00', 1), ('2027-01-07 08:02:00', 1),
                  ('2027-01-08 08:01:00', 2)):
        eq(fines(c, sid, at), n, at)


@test('K5 registered stay, on time or late: linked, free until the registered exit')
def _(c):
    g = guard(c)
    for at in ('2027-01-06 06:30:00', '2027-01-06 11:00:00', '2027-01-07 09:00:00'):
        r = registered(c)
        reg = file_stay(c, g, r.plate)
        sid = enter(c, g, r.plate, at)
        eq(linked(c, reg), sid, f'linked, entry {at}')
        eq(fines(c, sid, PLAN_OUT), 0, 'until the registered exit')
        eq(fines(c, sid, '2027-01-08 18:01:00'), 1, 'after it')


@test('K6 entry just before the registered exit still has the normal 24 hours')
def _(c):
    g, r = guard(c), registered(c)
    file_stay(c, g, r.plate)
    sid = enter(c, g, r.plate, '2027-01-08 17:00:00')
    eq(fines(c, sid, '2027-01-09 16:59:00'), 0, 'within 24 h')
    eq(fines(c, sid, '2027-01-09 17:01:00'), 1, 'after 24 h')


@test('K7 unused registration: filing again replaces the dates, old dates audited; a used one is locked')
def _(c):
    g, g2, r = guard(c), guard(c), registered(c)
    reg = file_stay(c, g, r.plate)
    again = file_stay(c, g2, r.plate, '2027-01-12 08:00:00', '2027-01-14 08:00:00', at='2027-01-11 09:00:00')
    eq(again, reg, 'same registration')
    eq(q(c, "SELECT changed_by, LEFT(JSON_UNQUOTE(old_value->'$.expected_entry_at'), 10) FROM audit_logs "
            "WHERE table_name = 'parking_registrations' AND record_id = %s AND action = 'UPDATE'", (reg,)),
       [(g2, '2027-01-06')], 'audit')
    refused(c, "UPDATE parking_registrations SET expected_exit_at = '2027-02-01' WHERE registration_id = %s", (reg,))
    sid = enter(c, g, r.plate, '2027-01-12 08:00:00')
    eq(linked(c, reg), sid, 'linked')
    refused(c, "UPDATE parking_registrations SET expected_exit_at = '2027-02-01' WHERE registration_id = %s", (reg,))
    set_now(c, '2027-01-13 08:00:00')
    check(file_stay(c, g, r.plate, '2027-01-20 08:00:00', '2027-01-22 08:00:00', at='2027-01-13 08:00:00') != reg,
          'next stay is a new registration')


@test('K8 resident student: free only in the dormitory lot; no area or another area is fined')
def _(c):
    g = guard(c)
    for kind, n in (('DORMITORY', 0), (None, 1), ('MOTORCYCLE', 1)):
        r = registered(c)
        ex(c, "UPDATE persons SET dormitory_resident = TRUE WHERE person_id = %s", (r.person,))
        sid = enter(c, g, r.plate, '2027-01-06 08:00:00')
        if kind:
            call(c, 'sp_set_parking_area', g, sid, area(c, kind))
        eq(fines(c, sid, '2027-01-07 09:00:00'), n, f'area {kind}')


@test('K9 exit between the limit and the next job run is recorded; exit in time is not; no duplicates')
def _(c):
    g = guard(c)
    for at, n in (('2027-01-07 07:59:00', 0), ('2027-01-07 08:00:00', 0), ('2027-01-07 08:00:30', 1),
                  ('2027-01-08 08:00:30', 2)):
        r = registered(c)
        sid = enter(c, g, r.plate, '2027-01-06 08:00:00')
        set_now(c, at)
        eq(exit_(c, MAIN_OUT, r.plate, card=r.card)[0], 'ACCEPTED', 'exit')
        eq(q1(c, "SELECT COUNT(*) FROM parking_violations WHERE session_id = %s", (sid,)), n, f'exit {at}')
        eq(fines(c, sid, '2027-01-09 12:00:00'), n, 'job after the exit adds nothing')
    r = registered(c)
    sid = enter(c, g, r.plate, '2027-01-06 08:00:00')
    eq(fines(c, sid, '2027-01-07 08:01:00'), 1, 'job first')
    override_exit(c, MAIN_OUT, r.plate, g)
    eq(q1(c, "SELECT COUNT(*) FROM parking_violations WHERE session_id = %s", (sid,)), 1, 'then exit: no duplicate')


@test('K10 a non-electric taxi is refused from 4 January 2027, an electric one enters')
def _(c):
    adm, g, r = admin(c), guard(c), registered(c, vtype=CAR)
    call(c, 'sp_set_vehicle_policy', adm, r.vehicle, False, 'TAXI', None, None)
    set_now(c, PLAN_IN)
    eq(entry(c, MAIN_IN, r.plate, card=r.card)[:2], ('REJECTED', 'SERVICE_NOT_ELECTRIC'), 'petrol taxi')
    call(c, 'sp_set_vehicle_policy', adm, r.vehicle, True, 'TAXI', 'LFP', 'CCS2')
    eq(entry(c, MAIN_IN, r.plate, card=r.card)[0], 'ACCEPTED', 'electric taxi')


@test('K11 a guest vehicle is judged by the same 24 hours, whoever drives it; no dormitory exception')
def _(c):
    g = guard(c)
    for vtype, fee in ((MOTORCYCLE, 50000), (CAR, 120000)):
        plate = H(uid('plate'))
        set_now(c, '2027-01-06 07:00:00')
        guest_pass(c, g, plate, valid_until='2027-01-12 07:00:00', vtype=vtype)
        set_now(c, '2027-01-06 08:00:00')
        res, _why, sid = entry(c, MAIN_IN, plate)
        eq(res, 'ACCEPTED', 'entry')
        check('resident' in refused_call(c, 'sp_set_parking_area', g, sid, area(c, 'DORMITORY')), 'dormitory')
        eq(fines(c, sid, '2027-01-07 08:00:00'), 0, 'at 24 h')
        eq(fines(c, sid, '2027-01-08 09:00:00'), 2, 'day 2 and day 3')
        eq(q1(c, "SELECT SUM(fee_vnd) FROM parking_violations WHERE session_id = %s", (sid,)), 2 * fee, 'fee')
        eq(exit_(c, MAIN_OUT, plate)[0], 'ACCEPTED', 'the fee does not block the exit')


if __name__ == '__main__':
    suite.run([INVARIANT_CHECK])
