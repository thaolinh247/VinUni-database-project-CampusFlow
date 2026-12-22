"""Shared harness for the security test files (test_audit.py, test_admin_procs.py,
test_actor_match.py, test_owner_isolation.py, test_permissions.py).

Builds on proc_testlib (fixtures, clock, call()). A suite registers tests with
@suite.test(name) and ends with suite.run(): one fresh root connection per test,
PASS / FAIL / ERROR per line, a final "N passed, M failed" line and exit code 1 on failure.
"""
import sys
import threading
import traceback
from proc_testlib import *          # noqa: F401,F403  (fixtures are re-exported)
import proc_testlib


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


def refused_call(c, proc, *args):
    """Call a procedure (actor set like the backend) expected to SIGNAL; return the message."""
    try:
        return call_refused(c, proc, *args)
    except proc_testlib.Refused as e:
        raise Fail(str(e))


def race(*jobs):
    """Run each job(conn) in its own thread, released together. A refused job gives
    ('refused', msg); any other DB error ('error', errno, msg)."""
    barrier = threading.Barrier(len(jobs))
    out = [None] * len(jobs)
    conns = [connect() for _ in jobs]

    def run(i):
        barrier.wait()
        try:
            out[i] = jobs[i](conns[i])
        except mysql.connector.Error as e:
            conns[i].rollback()
            out[i] = ('refused', e.msg) if e.sqlstate == '45000' else ('error', e.errno, e.msg)

    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(jobs))]
    for t in ts: t.start()
    for t in ts: t.join()
    for c in conns: c.close()
    return out


class Suite:
    def __init__(self):
        self.tests = []
        self.failures = []

    def test(self, name):
        def deco(fn):
            self.tests.append((name, fn))
            return fn
        return deco

    def run(self, final_checks=()):
        """final_checks: (name, fn(conn) -> problem string or None) run after all tests."""
        for name, fn in self.tests:
            c = connect()
            try:
                fn(c)
                print('PASS |', name)
            except Fail as e:
                self.failures.append(name); print('FAIL |', name, '|', e)
            except Exception as e:
                self.failures.append(name); print('ERROR|', name, '|', repr(e)); traceback.print_exc()
            finally:
                c.close()
        c = connect()
        for name, fn in final_checks:
            problem = fn(c)
            if problem:
                self.failures.append(name); print('FAIL |', name, '|', problem)
            else:
                print('PASS |', name)
        c.close()
        total = len(self.tests) + len(final_checks)
        print(f'{total - len(self.failures)} passed, {len(self.failures)} failed')
        sys.exit(1 if self.failures else 0)


def no_broken_invariants(c):
    broken = broken_invariants(c)
    return ', '.join(broken) if broken else None


INVARIANT_CHECK = ('all invariants hold over every row written by the tests', no_broken_invariants)
