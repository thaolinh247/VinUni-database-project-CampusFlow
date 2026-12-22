"""Tests for app/db.py request_connection: a pooled connection never carries one request's
user, transaction or unread rows into the next request.

Uses the setup account (root by default, app/config.py) with a pool of size 1, so every request reuses the
same physical connection. Needs a database with schema, seed, procedures and triggers.
    python3 app/test_connection_reuse.py
"""
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'sql'))
from mysql.connector import pooling  # noqa: E402
import mysql.connector  # noqa: E402
import db  # noqa: E402
import config  # noqa: E402
from proc_testlib import admin, connect, uid, q1  # noqa: E402

TESTS, failures = [], []
_user, _pw = config.setup_credentials()
ROOT = dict(user=_user, database=config.database(), **config.connection_kwargs(), **({'password': _pw} if _pw else {}))


def test(name):
    def deco(fn):
        TESTS.append((name, fn)); return fn
    return deco


class Fail(Exception):
    pass


def check(cond, what):
    if not cond:
        raise Fail(what)


def pool(reset=True):
    """The backend's own pool settings (db.make_pool); reset=False only to prove that
    request_connection's explicit reset works on its own."""
    if reset:
        return db.make_pool(*config.setup_credentials(), size=1, **config.connection_kwargs())
    return pooling.MySQLConnectionPool(pool_name=uid('p')[:60], pool_size=1, pool_reset_session=False,
                                       consume_results=True, autocommit=False, **ROOT)


def actor_now(p):
    with db.request_connection(p, None) as conn:      # a request with no user
        cur = conn.cursor(); cur.execute("SELECT @app_user_id"); v = cur.fetchone()[0]; cur.close()
        return v


def fixture_admin():
    c = connect(); a = admin(c); c.close(); return a


@test('C1 the next request never sees the previous user (pool reset on and off)')
def _():
    for reset in (True, False):         # False: only request_connection's own reset protects
        p = pool(reset)
        with db.request_connection(p, 12345) as conn:
            cur = conn.cursor(); cur.execute("SELECT @app_user_id"); check(cur.fetchone()[0] == 12345, 'set'); cur.close()
        check(actor_now(p) is None, f'leaked user (pool_reset_session={reset})')


@test('C2 error with unread rows: the original error surfaces and the connection still works')
def _():
    p = pool(reset=False)
    try:
        with db.request_connection(p, 777) as conn:
            cur = conn.cursor()
            cur.execute("SELECT * FROM gate_lanes")       # rows never read
            raise ValueError('original error')
    except ValueError as e:
        check(str(e) == 'original error', 'original error kept')
    except mysql.connector.Error as e:
        raise Fail(f'cleanup error replaced the original one: {e}')
    else:
        raise Fail('no error raised')
    check(actor_now(p) is None, 'user cleared on the reused connection')


@test('C3 a half-done direct write is rolled back when the request fails')
def _():
    p = pool()
    adm = fixture_admin()
    name = uid('gate')
    try:
        with db.request_connection(p, adm) as conn:
            cur = conn.cursor()
            cur.execute("INSERT INTO gates (gate_name) VALUES (%s)", (name,))
            raise RuntimeError('crash before commit')
    except RuntimeError:
        pass
    c = connect()
    check(q1(c, "SELECT COUNT(*) FROM gates WHERE gate_name = %s", (name,)) == 0, 'insert rolled back')
    c.close()


@test('C4 a committed direct write stays, audited with the request user')
def _():
    p = pool()
    adm = fixture_admin()
    name = uid('gate')
    with db.request_connection(p, adm) as conn:
        cur = conn.cursor()
        cur.execute("INSERT INTO gates (gate_name) VALUES (%s)", (name,))
        gid = cur.lastrowid
        conn.commit()
    c = connect()
    check(q1(c, "SELECT changed_by FROM audit_logs WHERE table_name = 'gates' AND record_id = %s", (gid,)) == adm,
          'audited as the admin')
    c.close()


@test('C5 user 0 is passed as 0, not as "no user" (and the database refuses it as an actor)')
def _():
    p = pool()
    try:
        with db.request_connection(p, 0) as conn:
            cur = conn.cursor()
            cur.execute("SELECT @app_user_id"); check(cur.fetchone()[0] == 0, 'value 0 kept')
            cur.execute("INSERT INTO gates (gate_name) VALUES (%s)", (uid('gate'),))
        raise Fail('write as the system actor was allowed')
    except mysql.connector.Error as e:
        check('not an active ADMIN' in e.msg, e.msg)


@test('C6 (evidence) without consume_results the naive cleanup fails with "Unread result found"')
def _():
    p = pooling.MySQLConnectionPool(pool_name=uid('n')[:60], pool_size=1, **ROOT)
    conn = p.get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM gate_lanes")
        try:
            conn.cursor().execute("SET @app_user_id = NULL")
            print('     (note: this connector version did not fail here)')
        except mysql.connector.Error as e:
            check('Unread result' in str(e), f'unexpected error {e}')
    finally:
        try:
            conn.close()
        except mysql.connector.Error:
            pass


def main():
    for name, fn in TESTS:
        try:
            fn(); print('PASS |', name)
        except Fail as e:
            failures.append(name); print('FAIL |', name, '|', e)
        except Exception as e:
            failures.append(name); print('ERROR|', name, '|', repr(e)); traceback.print_exc()
    print(f'{len(TESTS) - len(failures)} passed, {len(failures)} failed')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
