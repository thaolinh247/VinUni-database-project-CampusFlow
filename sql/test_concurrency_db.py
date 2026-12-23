"""DB-level concurrency backstop tests for CampusFlow.

Two gates (threads, separate connections) race on the same vehicle WITHOUT any
procedure-level locking. The UNIQUE constraints alone must let exactly one win.
The real gate procedures add SELECT ... FOR UPDATE on the vehicle row on top of this;
procedure-level versions of these tests belong with sp_entry / sp_exit.

Run on a fresh database: schema.sql + seed_minimal.sql, then
  python3 test_concurrency_db.py
"""
import sys
import threading
import mysql.connector

import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: host / socket / credentials from env or .env)


def conn():
    return config.connect()


def setup():
    c = conn(); cur = c.cursor()
    cur.execute("INSERT INTO persons (person_type_id, full_name, email) VALUES (1,'Race Owner','race@test.local')")
    owner = cur.lastrowid
    cur.execute("INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) "
                "VALUES (1,%s,UNHEX(SHA2('race-plate',256)),0x00,'99X-***99')", (owner,))
    vehicle = cur.lastrowid
    cur.execute("INSERT INTO permits (vehicle_id, valid_from) VALUES (%s,'2026-01-01')", (vehicle,))
    permit = cur.lastrowid
    c.commit(); c.close()
    return owner, vehicle, permit


def race(work, n=2):
    """Run work(i) in n threads released at the same instant; return list of 'ok' / error text."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def run(i):
        c = conn(); c.start_transaction()
        try:
            barrier.wait()
            work(c.cursor(), i)
            c.commit(); results[i] = 'ok'
        except mysql.connector.Error as e:
            c.rollback(); results[i] = f'{e.errno} {e.msg}'
        finally:
            c.close()

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in ts]; [t.join() for t in ts]
    return results


def is_deadlock(result):
    return result.startswith('1213 ')


def lost_as_expected(results, reason, deadlock_ok=False):
    """Exactly one winner, and every loser lost for the expected reason. A lock timeout (1205), a
    lost connection or any other error is a failure. A deadlock (1213) is one too, unless
    deadlock_ok: InnoDB then chose the loser itself and rolled it back."""
    losers = [r for r in results if r != 'ok']
    return len(losers) == len(results) - 1 and all(
        reason in r or (deadlock_ok and is_deadlock(r)) for r in losers)


def scalar(sql, args=()):
    c = conn(); cur = c.cursor(); cur.execute(sql, args); v = cur.fetchone()[0]; c.close(); return v


def main():
    owner, vehicle, permit = setup()
    failures = 0

    # Test 1: two gates open a session for the same vehicle at the same time. Without the vehicle
    # lock both INSERTs meet on the unique index, so InnoDB may end the race with a deadlock
    # instead of a duplicate key, depending on timing. Either way exactly one session is opened.
    # (The procedures lock the vehicle first; there a deadlock is a failure, test C1.)
    deadlocks = 0
    for rnd in range(20):
        res = race(lambda cur, i: cur.execute(
            "INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, permit_id, entry_lane_id, entry_time) "
            "VALUES (%s,1,%s,%s,NOW(3))", (vehicle, permit, 1 if i == 0 else 3)))
        opened = scalar("SELECT COUNT(*) FROM parking_sessions WHERE vehicle_id=%s AND exit_time IS NULL", (vehicle,))
        deadlocks += any(is_deadlock(r) for r in res)
        if not lost_as_expected(res, 'uq_sessions_one_open', deadlock_ok=True) or opened != 1:
            failures += 1; print('T1 FAIL', rnd, res, opened)
        # close it for the next round
        c = conn(); cur = c.cursor()
        cur.execute("UPDATE parking_sessions SET exit_time=NOW(3), exit_lane_id=2 "
                    "WHERE vehicle_id=%s AND exit_time IS NULL", (vehicle,))
        c.commit(); c.close()
    print('T1 same-vehicle double entry, 20 rounds:', 'PASS' if failures == 0 else 'FAIL',
          f'({deadlocks} lost by deadlock, the others by duplicate key)')

    # Test 2: two gates accept the same EXIT code for the open session at the same time
    f2 = 0
    for rnd in range(20):
        c = conn(); cur = c.cursor()
        cur.execute("INSERT INTO parking_sessions (vehicle_id, applied_person_type_id, permit_id, entry_lane_id, entry_time) "
                    "VALUES (%s,1,%s,1,NOW(3) - INTERVAL 1 MINUTE)", (vehicle, permit))
        session = cur.lastrowid
        cur.execute("INSERT INTO access_codes (vehicle_id, code_type, code_hmac, created_at, expires_at) "
                    "VALUES (%s,'EXIT',UNHEX(SHA2(%s,256)),NOW(3),NOW(3) + INTERVAL 1 HOUR)",
                    (vehicle, f'exit-{rnd}'))
        code = cur.lastrowid
        c.commit(); c.close()

        def use_code(cur, i):
            # what a naive exit would do without locking: stamp the code, close the session with it
            cur.execute("UPDATE access_codes SET used_at=NOW(3) WHERE code_id=%s AND valid_flag=1", (code,))
            if cur.rowcount != 1:
                raise mysql.connector.Error(errno=0, msg='code already used')
            cur.execute("UPDATE parking_sessions SET exit_time=NOW(3), exit_lane_id=%s, exit_code_id=%s "
                        "WHERE session_id=%s AND exit_time IS NULL", (2 if i == 0 else 4, code, session))
            if cur.rowcount != 1:
                raise mysql.connector.Error(errno=0, msg='session already closed')
        res = race(use_code)
        used = scalar("SELECT COUNT(*) FROM parking_sessions WHERE exit_code_id=%s", (code,))
        if not lost_as_expected(res, 'code already used') or used != 1:
            f2 += 1; print('T2 FAIL', rnd, res, used)
    print('T2 same EXIT code at two gates, 20 rounds:', 'PASS' if f2 == 0 else 'FAIL')
    print('example loser:', res)
    sys.exit(1 if failures or f2 else 0)


if __name__ == '__main__':
    main()
