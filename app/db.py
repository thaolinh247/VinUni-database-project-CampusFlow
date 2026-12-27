"""Database access for the Flask backend: one connection pool per MySQL account, and the
per-request rules the database relies on.

    pools = make_pools(config)                    # once, at start-up
    with request_connection(pools['cf_admin'], user_id) as conn:
        cur = conn.cursor()
        cur.execute("UPDATE gates SET status = %s WHERE gate_id = %s", ('INACTIVE', 2))
        conn.commit()                             # direct writes must commit themselves

What request_connection guarantees (security plan section 7):
  * SET @app_user_id = <logged-in user> before the request. Audit triggers and every
    procedure with a user parameter check it; without it the database refuses to write.
  * Afterwards, even after an exception: rollback() (drops a half-done direct write; the
    stored procedures commit by themselves), then SET @app_user_id = NULL, then the
    connection goes back to the pool. The next request can never inherit the user.
  * The pool is built with consume_results=True: if a request fails before reading all
    its rows, the cleanup still works, the original error is the one raised, and the
    connection is still usable. Without it the cleanup fails with "Unread result found",
    hides the real error and leaves a broken connection in the pool.
  * pool_reset_session=True (the connector default) also clears session variables when
    the connection returns; the explicit reset above is a second line of defence.

Never use user_id truthiness: the system actor is user 0. Login uses the cf_auth pool and
sp_auth_lookup (no @app_user_id, nobody is logged in yet).
Always pass values as parameters (%s), never by formatting the SQL string.
"""
import contextlib
import logging
import random
import time

from mysql.connector import pooling
import mysql.connector

try:                                   # `from app import db` (Flask package)
    from . import config
except ImportError:                    # scripts that put app/ on sys.path
    import config

log = logging.getLogger(__name__)

ACCOUNTS = ('cf_guard', 'cf_owner', 'cf_admin', 'cf_analyst', 'cf_auth')
ROLE_ACCOUNT = {'GUARD': 'cf_guard', 'OWNER': 'cf_owner', 'ADMIN': 'cf_admin', 'ANALYST': 'cf_analyst'}


def make_pool(account, password, size=5, **conn_kw):
    """conn_kw: host / port or unix_socket and database; defaults from app/config.py."""
    if not ({'host', 'unix_socket'} & conn_kw.keys()):
        conn_kw.update(config.connection_kwargs())
    conn_kw.setdefault('database', config.database())
    if not password:
        conn_kw.pop('password', None)
    return pooling.MySQLConnectionPool(
        pool_name=f'{account}_pool', pool_size=size, pool_reset_session=True,
        user=account, consume_results=True, autocommit=False,
        **({'password': password} if password else {}), **conn_kw)


def make_pools(passwords, size=5, **conn_kw):
    """passwords: account -> password (from the environment, never the repository)."""
    return {acct: make_pool(acct, passwords[acct], size, **conn_kw) for acct in ACCOUNTS}


def _set_actor(conn, user_id):
    cur = conn.cursor()
    try:
        cur.execute("SET @app_user_id = %s", (user_id,))
    finally:
        cur.close()


@contextlib.contextmanager
def request_connection(pool, user_id):
    """A pooled connection acting for user_id for the length of one request.
    user_id=None is only for the cf_auth pool (login) and the gate devices."""
    conn = pool.get_connection()
    try:
        _set_actor(conn, user_id)
        yield conn
    finally:
        # Cleanup must never replace the request's own exception, so its errors are logged.
        try:
            conn.rollback()
            _set_actor(conn, None)
        except mysql.connector.Error:
            log.exception('connection cleanup failed')
        try:
            conn.close()          # back to the pool (pool_reset_session also clears variables;
        except mysql.connector.Error:   # a dead connection is reconnected by the pool on reuse)
            log.exception('returning the connection to the pool failed')


RETRY_ERRNOS = (1205, 1213)            # lock wait timeout, deadlock
CALL_ATTEMPTS = 3


def call_proc(conn, proc, args, attempts=CALL_ATTEMPTS):
    """Call a procedure; returns (out_args, rows of every result set).

    A deadlock or lock wait timeout is retried with the same arguments, up to `attempts` calls
    in all, after a short random pause. That is safe because every writing procedure is one
    transaction and rolls it back on an error; for the gates the request_id stays the same, so
    even a call that did commit is replayed, not repeated. Refusals (SQLSTATE 45000) and other
    errors are raised at once. Inside a transaction the caller already opened there is no retry:
    the rollback would silently drop the caller's own statements."""
    if conn.in_transaction:
        attempts = 1
    for attempt in range(1, attempts + 1):
        cur = conn.cursor()
        try:
            out = cur.callproc(proc, args)
            rows = [r for rs in cur.stored_results() for r in rs.fetchall()]
            return out, rows
        except mysql.connector.Error as e:
            if e.errno not in RETRY_ERRNOS or attempt == attempts:
                raise
            log.warning('%s: error %s, retry %d of %d', proc, e.errno, attempt, attempts - 1)
        finally:
            cur.close()
        conn.rollback()
        time.sleep(random.uniform(0.02, 0.1) * attempt)
