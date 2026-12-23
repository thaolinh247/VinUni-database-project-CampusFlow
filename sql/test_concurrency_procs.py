"""Procedure-level concurrency tests for CampusFlow (docs/test_plan.md C1-C9, C11-C17, R27).

Threads with their own connections are released at the same instant (threading.Barrier)
and call the real procedures, like gates and browser tabs would. Each scenario runs
ROUNDS times on fresh fixtures; after every scenario the global invariants are checked.
A deadlock or any unexpected error fails the test.

Run after test_procedures.py's setup (fresh schema + seed + procedures.sql + jobs.sql):
  python3 test_concurrency_procs.py
"""
import itertools
import os
import random
import sys
import threading
import time
import mysql.connector
from proc_testlib import *

ROUNDS = int(os.environ.get('ROUNDS', 50))
c15_round = itertools.count()
last_race = {'seconds': 0.0}
failures = []


def race(*jobs):
    """Run each job(conn) in its own thread, all released together. Returns results in order;
    a refused procedure gives ('refused', msg), any other DB error ('error', errno, msg)."""
    n = len(jobs)
    barrier = threading.Barrier(n)
    out = [None] * n
    conns = [connect() for _ in range(n)]
    t_start, t_end = [0.0] * n, [0.0] * n

    def run(i):
        c = conns[i]
        barrier.wait()
        t_start[i] = time.time()
        try:
            out[i] = jobs[i](c)
        except mysql.connector.Error as e:
            c.rollback()
            out[i] = ('refused', e.msg) if e.sqlstate == '45000' else ('error', e.errno, e.msg)
        t_end[i] = time.time()

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts: t.start()
    for t in ts: t.join()
    for c in conns: c.close()
    last_race['seconds'] = max(t_end) - min(t_start)
    return out


def errors(results):
    return [r for r in results if isinstance(r, tuple) and r and r[0] == 'error']


def scenario(name, rounds=ROUNDS):
    def deco(fn):
        c = connect()
        bad = None
        t0 = time.time()
        try:
            for i in range(rounds):
                msg = fn(c)
                if msg:
                    bad = f'round {i + 1}: {msg}'
                    break
        except Exception as e:
            bad = repr(e)
        broken = broken_invariants(c)
        if broken and not bad:
            bad = 'invariants broken: ' + ', '.join(broken)
        c.close()
        dt = time.time() - t0
        if bad:
            failures.append(name); print(f'FAIL | {name} | {bad}')
        else:
            print(f'PASS | {name} | {rounds} rounds, {dt:.1f}s')
        return fn
    return deco


def accepted(results):
    return sum(1 for r in results if isinstance(r, tuple) and r and r[0] == 'ACCEPTED')


@scenario('C1 two gates call sp_entry for the same vehicle at the same instant')
def _(c):
    r = registered(c)
    res = race(lambda k: entry(k, MAIN_IN, r.plate, card=r.card),
               lambda k: entry(k, SIDE_IN, r.plate, card=r.card))
    if errors(res): return f'errors {errors(res)}'
    if accepted(res) != 1: return f'accepted {accepted(res)}: {res}'
    if sorted(x[1] or '' for x in res) != ['', 'DUPLICATE_ENTRY']: return f'reasons {res}'
    if q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s", (r.vehicle,)) != 1: return 'sessions != 1'


@scenario('C2 two gates scan the same EXIT code at the same instant')
def _(c):
    r = registered(c)
    entry(c, MAIN_IN, r.plate, card=r.card)
    code_id, tok = new_code(c, r, 'EXIT')
    res = race(lambda k: exit_(k, MAIN_OUT, r.plate, code=tok),
               lambda k: exit_(k, SIDE_OUT, r.plate, code=tok))
    if errors(res): return f'errors {errors(res)}'
    if accepted(res) != 1: return f'accepted {accepted(res)}: {res}'
    if q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE exit_code_id=%s", (code_id,)) != 1: return 'code not used once'


@scenario('C3 different vehicles at different gates in parallel', rounds=5)
def _(c):
    n = 8
    regs = [registered(c) for _ in range(2 * n)]
    t0 = time.time()
    for r in regs[:n]:                                       # serial baseline
        if entry(c, MAIN_IN, r.plate, card=r.card)[0] != 'ACCEPTED': return 'serial entry refused'
    serial = time.time() - t0
    res = race(*[(lambda k, r=r, i=i: entry(k, MAIN_IN if i % 2 else SIDE_IN, r.plate, card=r.card))
                 for i, r in enumerate(regs[n:])])
    parallel = last_race['seconds']
    if errors(res): return f'errors {errors(res)}'
    if accepted(res) != n: return f'accepted {accepted(res)} of {n}'
    print(f'       serial {n} entries {serial * 1000:.0f} ms, parallel {parallel * 1000:.0f} ms')


@scenario('C3b a vehicle held locked does not block another vehicle (no global lock)', rounds=5)
def _(c):
    a = registered(c); b = registered(c)
    holder = connect()
    cur = holder.cursor()
    cur.execute("START TRANSACTION")
    cur.execute("SELECT vehicle_id FROM vehicles WHERE vehicle_id=%s FOR UPDATE", (a.vehicle,)); cur.fetchall()
    k = connect()
    cur2 = k.cursor(); cur2.execute("SET SESSION innodb_lock_wait_timeout = 1"); cur2.close()
    t0 = time.time()
    res_b = entry(k, MAIN_IN, b.plate, card=b.card)
    took = time.time() - t0
    try:
        entry(k, SIDE_IN, a.plate, card=a.card)
        blocked = False
    except mysql.connector.Error as e:
        k.rollback(); blocked = e.errno == 1205
    holder.rollback(); holder.close(); k.close()
    if res_b[0] != 'ACCEPTED' or took > 0.5: return f'B waited {took:.2f}s: {res_b}'
    if not blocked: return 'A was not serialized behind the held lock'


@scenario('C4 mixed entry/exit load, many threads', rounds=3)
def _(c):
    regs = [registered(c) for _ in range(6)]
    g = guard(c)
    plates = [H(uid('plate')) for _ in range(3)]
    for p in plates:
        guest_pass(c, g, p, valid_until='2026-12-22 10:00:00')

    def worker(k):
        rnd = random.Random()
        n_err = []
        for _ in range(40):
            r = rnd.choice(regs)
            op = rnd.random()
            try:
                if op < 0.4:
                    entry(k, rnd.choice((MAIN_IN, SIDE_IN)), r.plate, card=r.card)
                elif op < 0.8:
                    exit_(k, rnd.choice((MAIN_OUT, SIDE_OUT)), r.plate, card=r.card)
                elif op < 0.9:
                    p = rnd.choice(plates)
                    (entry if rnd.random() < 0.5 else exit_)(k, rnd.choice((MAIN_IN, MAIN_OUT)), p)
                else:
                    try:
                        new_code(k, r, rnd.choice(('ENTRY', 'EXIT')))
                    except mysql.connector.Error as e:
                        k.rollback()
                        if e.sqlstate != '45000': raise
            except mysql.connector.Error as e:
                k.rollback(); n_err.append((e.errno, e.msg))
        return ('done', n_err)

    res = race(*[worker for _ in range(8)])
    errs = [e for r in res for e in (r[1] if r[0] == 'done' else [r])]
    if errs: return f'errors {errs[:3]}'


@scenario('C5 two gates call sp_exit with the owner card at the same instant')
def _(c):
    r = registered(c)
    entry(c, MAIN_IN, r.plate, card=r.card)
    res = race(lambda k: exit_(k, MAIN_OUT, r.plate, card=r.card),
               lambda k: exit_(k, SIDE_OUT, r.plate, card=r.card))
    if errors(res): return f'errors {errors(res)}'
    if sorted(x[1] or '' for x in res) != ['', 'NO_OPEN_SESSION']: return f'{res}'
    if q1(c, "SELECT COUNT(*) FROM gate_events WHERE vehicle_id=%s AND direction='OUT'", (r.vehicle,)) != 2:
        return 'both not logged'


@scenario('C6 the same request_id sent twice at the same instant (gate retry)')
def _(c):
    r = registered(c)
    rid = uid('req')
    res = race(lambda k: entry(k, MAIN_IN, r.plate, card=r.card, rid=rid),
               lambda k: entry(k, MAIN_IN, r.plate, card=r.card, rid=rid))
    if errors(res): return f'errors {errors(res)}'
    if res[0] != res[1] or res[0][0] != 'ACCEPTED': return f'results differ {res}'
    if q1(c, "SELECT COUNT(*) FROM gate_events WHERE request_id=%s", (rid,)) != 1: return 'events != 1'
    if q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s", (r.vehicle,)) != 1: return 'sessions != 1'


@scenario('C6b the same request_id at the same instant for an unknown plate (no vehicle lock)')
def _(c):
    rid = uid('req')
    plate = H(uid('ghost'))
    res = race(lambda k: entry(k, MAIN_IN, plate, rid=rid), lambda k: entry(k, MAIN_IN, plate, rid=rid))
    if errors(res): return f'errors {errors(res)}'
    if res[0] != res[1] or res[0][1] != 'UNKNOWN_VEHICLE': return f'{res}'
    if q1(c, "SELECT COUNT(*) FROM gate_events WHERE request_id=%s", (rid,)) != 1: return 'events != 1'


@scenario('C7 owner creates a QR code from two browser tabs at the same instant')
def _(c):
    r = registered(c)
    res = race(lambda k: new_code(k, r, 'ENTRY'), lambda k: new_code(k, r, 'ENTRY'))
    if errors(res): return f'errors {errors(res)}'
    if q1(c, "SELECT COUNT(*) FROM access_codes WHERE vehicle_id=%s AND valid_flag=1", (r.vehicle,)) != 1:
        return 'valid codes != 1'
    if q1(c, "SELECT COUNT(*) FROM access_codes WHERE vehicle_id=%s", (r.vehicle,)) != 2: return 'both not created'


@scenario('C8 owner exits by card while a friend scans the EXIT code at another gate')
def _(c):
    r = registered(c)
    _, _, sid = entry(c, MAIN_IN, r.plate, card=r.card)
    code_id, tok = new_code(c, r, 'EXIT')
    res = race(lambda k: exit_(k, MAIN_OUT, r.plate, card=r.card),
               lambda k: exit_(k, SIDE_OUT, r.plate, code=tok))
    if errors(res): return f'errors {errors(res)}'
    if accepted(res) != 1: return f'accepted {accepted(res)}: {res}'
    used, revoked = q(c, "SELECT used_at IS NOT NULL, revoked_at IS NOT NULL FROM access_codes WHERE code_id=%s",
                      (code_id,))[0]
    if used + revoked != 1: return f'code used={used} revoked={revoked}'


@scenario('C9 owner revokes a code while it is being scanned')
def _(c):
    r = registered(c)
    code_id, tok = new_code(c, r, 'ENTRY')
    res = race(lambda k: entry(k, MAIN_IN, r.plate, code=tok),
               lambda k: call(k, 'sp_revoke_access_code', r.user, code_id, None))
    if errors(res): return f'errors {errors(res)}'
    scan, rev = res[0], res[1][2]
    used, revoked = q(c, "SELECT used_at IS NOT NULL, revoked_at IS NOT NULL FROM access_codes WHERE code_id=%s",
                      (code_id,))[0]
    scan_won = scan[0] == 'ACCEPTED' and rev == 0 and used and not revoked
    revoke_won = scan[1] == 'CODE_REVOKED' and rev == 1 and revoked and not used
    if not (scan_won or revoke_won): return f'scan={scan} revoke={rev} used={used} revoked={revoked}'


@scenario('C11 sp_transfer_vehicle and sp_entry for the same vehicle at the same instant')
def _(c):
    r = registered(c)
    a = admin(c); buyer = person(c)
    res = race(lambda k: entry(k, MAIN_IN, r.plate, card=r.card),
               lambda k: call(k, 'sp_transfer_vehicle', a, r.vehicle, buyer, None))
    if errors(res): return f'errors {errors(res)}'
    ent, tr = res
    entry_won = ent[0] == 'ACCEPTED' and tr[0] == 'refused' and 'on campus' in tr[1]
    transfer_won = tr[0] != 'refused' and ent == ('REJECTED', 'CARD_INVALID', None)
    if not (entry_won or transfer_won): return f'entry={ent} transfer={tr}'


@scenario('R27 two admins issue overlapping permits for one vehicle at the same instant')
def _(c):
    r = registered(c, with_permit=False)
    a1, a2 = admin(c), admin(c)
    res = race(lambda k: call(k, 'sp_issue_permit', a1, r.vehicle, '2026-09-01', None, None),
               lambda k: call(k, 'sp_issue_permit', a2, r.vehicle, '2026-10-01', '2027-01-01', None))
    if errors(res): return f'errors {errors(res)}'
    refused = [x for x in res if x[0] == 'refused']
    if len(refused) != 1 or 'overlaps' not in refused[0][1]: return f'{res}'
    if q1(c, "SELECT COUNT(*) FROM permits WHERE vehicle_id=%s", (r.vehicle,)) != 1: return 'permits != 1'


@scenario('C13 two different requests with the same request_id at the same instant')
def _(c):
    a, b = registered(c), registered(c)
    rid = uid('req')
    res = race(lambda k: entry(k, MAIN_IN, a.plate, card=a.card, rid=rid),
               lambda k: entry(k, SIDE_IN, b.plate, card=b.card, rid=rid))
    if errors(res): return f'errors {errors(res)}'
    if accepted(res) != 1: return f'accepted {accepted(res)}: {res}'
    if ('REJECTED', 'REQUEST_CONFLICT', None) not in res: return f'no conflict: {res}'
    if q1(c, "SELECT COUNT(*) FROM gate_events WHERE request_id=%s", (rid,)) != 1: return 'events != 1'
    inside = q1(c, "SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id IN (%s,%s)", (a.vehicle, b.vehicle))
    if inside != 1: return f'sessions {inside}'



@scenario('C14 sp_transfer_vehicle and sp_register_vehicle for the same plate at the same instant')
def _(c):
    r, buyer, other = registered(c), person(c), person(c)
    seller_admin, reg_admin = admin(c), admin(c)
    sale, reg = race(
        lambda k: call(k, 'sp_transfer_vehicle', seller_admin, r.vehicle, buyer, None),
        lambda k: call(k, 'sp_register_vehicle', reg_admin, other, MOTORCYCLE, r.plate, b'\x00', '00X-***00', None))
    if errors([sale, reg]): return f'errors {errors([sale, reg])}'
    if sale[0] == 'refused': return f'sale refused: {sale}'
    if reg[0] != 'refused' or 'already ACTIVE' not in reg[1]: return f'registration not refused: {reg}'
    rows = q(c, "SELECT owner_person_id FROM vehicles WHERE plate_hmac = %s AND status = 'ACTIVE'", (r.plate,))
    if rows != [(buyer,)]: return f'ACTIVE rows {rows}'



@scenario('C15 admin edits an unused policy while the first session is opened with it')
def _(c):
    r = registered(c, ptype=TRAINEE)
    pid = ex(c, "INSERT INTO access_policies (person_type_id, action, priority, max_dwell_minutes) "
                "VALUES (%s,'ALLOW',50,30)", (TRAINEE,))
    edit = "UPDATE access_policies SET max_dwell_minutes = 60 WHERE policy_id = %s"

    def slow_edit(k):                                        # the edit is still uncommitted when the entry runs
        cur = k.cursor(); cur.execute(edit, (pid,)); held.set(); time.sleep(0.03); k.commit(); cur.close()
        return 'edited'

    def entry_after_edit(k):
        held.wait(5)
        return entry(k, MAIN_IN, r.plate, card=r.card)
    try:
        held = threading.Event()
        if next(c15_round) % 2:                              # half the rounds: forced overlap; half: free race
            res = race(slow_edit, entry_after_edit)
        else:
            res = race(lambda k: ex(k, edit, (pid,)) or 'edited',
                       lambda k: entry(k, MAIN_IN, r.plate, card=r.card))
        if errors(res): return f'errors {errors(res)}'
        if accepted(res) != 1: return f'entry not accepted: {res}'
        limits = q(c, "SELECT s.applied_max_dwell_minutes, p.max_dwell_minutes FROM parking_sessions s "
                      "JOIN access_policies p ON p.policy_id = s.policy_id WHERE s.policy_id = %s", (pid,))
        want = 60 if res[0] == 'edited' else 30              # refused edit: the session came first
        if limits != [(want, want)]: return f'{res}: session / policy limits {limits}'
    finally:
        ex(c, "UPDATE access_policies SET status = 'INACTIVE' WHERE policy_id = %s", (pid,))



@scenario('C16 two guards issue a pass for the same new plate at the same instant')
def _(c):
    g1, g2, plate = guard(c), guard(c), H(uid('plate'))
    res = race(lambda k: guest_pass(k, g1, plate), lambda k: guest_pass(k, g2, plate))
    if errors(res) or any(x[0] == 'refused' for x in res): return f'{res}'
    if q1(c, "SELECT COUNT(*) FROM vehicles WHERE plate_hmac = %s", (plate,)) != 1: return 'vehicles != 1'
    usable = q1(c, "SELECT COUNT(*) FROM guest_passes WHERE vehicle_id = %s AND status = 'ACTIVE'", (res[0][1],))
    if usable != 1: return f'ACTIVE passes {usable}'


@scenario('C17 an exit waits for the vehicle lock while the entry commits (real clock)', rounds=5)
def _(c):
    r, rid_in, rid_out = registered(c), uid('req'), uid('req')
    locked = threading.Event()

    def slow_entry(k):               # the writes of an entry, committed late, on a connection we control
        cur = k.cursor()
        cur.execute("SET TIMESTAMP = DEFAULT")
        cur.execute("SELECT 1 FROM vehicles WHERE vehicle_id = %s FOR UPDATE", (r.vehicle,)); cur.fetchall()
        locked.set(); time.sleep(0.3)                        # the exit starts and waits meanwhile
        cur.execute("INSERT INTO parking_sessions (vehicle_id, permit_id, entry_card_id, entry_lane_id, "
                    "applied_person_type_id, entry_time) VALUES (%s,%s,%s,%s,%s,NOW(3))",
                    (r.vehicle, r.permit, r.card_id, MAIN_IN, STUDENT))
        cur.execute("INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, card_id, direction, "
                    "result, event_time) VALUES (%s,%s,%s,%s,%s,'IN','ACCEPTED',NOW(3))",
                    (rid_in, MAIN_IN, r.vehicle, cur.lastrowid, r.card_id))
        k.commit(); cur.close()

    def waiting_exit(k):
        cur = k.cursor(); cur.execute("SET TIMESTAMP = DEFAULT"); cur.close()
        locked.wait(5)
        return exit_(k, MAIN_OUT, r.plate, card=r.card, rid=rid_out)
    res = race(slow_entry, waiting_exit)
    if errors(res): return f'errors {errors(res)}'
    if res[1][0] != 'ACCEPTED': return f'exit not accepted: {res}'
    row = q(c, "SELECT s.exit_time = s.entry_time, e.event_time < s.entry_time FROM gate_events e "
               "JOIN parking_sessions s ON s.session_id = e.session_id WHERE e.request_id = %s", (rid_out,))
    if row != [(1, 1)]: return f'exit at entry time, request logged earlier: {row}'

@scenario('C12 the overstay / expired-pass job runs while the vehicle exits')
def _(c):
    g, plate = guard(c), H(uid('plate'))
    guest_pass(c, g, plate, ptype=DELIVERY, valid_until='2026-12-21 10:20:00')
    sid = entry(c, MAIN_IN, plate)[2]

    def at_1031(fn):
        def job(k):
            set_now(k, '2026-12-21 10:31:00')
            return fn(k)
        return job
    res = race(at_1031(lambda k: exit_(k, MAIN_OUT, plate)), at_1031(lambda k: call(k, 'sp_job_session_alerts')))
    if errors(res): return f'errors {errors(res)}'
    if res[0][0] != 'ACCEPTED': return f'exit not accepted: {res[0]}'
    n = dict(q(c, "SELECT alert_type, COUNT(*) FROM alerts WHERE session_id = %s GROUP BY alert_type", (sid,)))
    # EXPIRED_PASS comes from whichever was first; OVERSTAY only if the job was
    if n.get('EXPIRED_PASS') != 1 or n.get('OVERSTAY', 0) > 1: return f'alerts {n}'


@scenario('C12b the job waits for a vehicle that is leaving: no alert for it, the others still get theirs', rounds=5)
def _(c):
    g = guard(c)
    # three overstaying deliveries; the middle one leaves, so whichever way the job reads its
    # list, one vehicle comes after it and must not be left for the next run
    cars = []
    for _i in range(3):
        plate = H(uid('plate'))
        vehicle = guest_pass(c, g, plate, ptype=DELIVERY)[1]
        cars.append((vehicle, entry(c, MAIN_IN, plate)[2]))
    vehicle, sid = cars[1]
    locked = threading.Event()

    def slow_exit(k):                # the writes of an exit, committed late, on a connection we control
        set_now(k, '2026-12-21 10:31:00')
        cur = k.cursor()
        cur.execute("SELECT 1 FROM vehicles WHERE vehicle_id = %s FOR UPDATE", (vehicle,)); cur.fetchall()
        locked.set(); time.sleep(0.3)                        # the job finds the open session and waits
        cur.execute("UPDATE parking_sessions SET exit_time = NOW(3), exit_lane_id = %s WHERE session_id = %s",
                    (MAIN_OUT, sid))
        cur.execute("INSERT INTO gate_events (request_id, lane_id, vehicle_id, session_id, direction, result, "
                    "event_time) VALUES (%s,%s,%s,%s,'OUT','ACCEPTED',NOW(3))", (uid('req'), MAIN_OUT, vehicle, sid))
        k.commit(); cur.close()

    def job(k):
        set_now(k, '2026-12-21 10:31:00')
        locked.wait(5)
        t0 = time.time()
        call(k, 'sp_job_session_alerts')
        return time.time() - t0
    res = race(slow_exit, job)
    if errors(res): return f'errors {errors(res)}'
    if res[1] < 0.2: return f'the job did not wait: {res[1]:.3f} s'
    n = q1(c, "SELECT COUNT(*) FROM alerts WHERE session_id = %s", (sid,))
    if n: return f'{n} alerts for a session already closed'
    for _v, other in (cars[0], cars[2]):
        n = q1(c, "SELECT COUNT(*) FROM alerts WHERE session_id = %s AND alert_type = 'OVERSTAY'", (other,))
        if n != 1: return f'{n} OVERSTAY alerts for a vehicle still on campus, want 1'


print(f'{len(failures)} failed')
sys.exit(1 if failures else 0)
