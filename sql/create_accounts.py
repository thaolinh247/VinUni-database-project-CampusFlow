"""Create (or re-key) the five MySQL login accounts and give each its role from roles.sql.

    python3 sql/create_accounts.py            # after roles.sql

Passwords come from the environment or from a .env file at the repository root (never
from this repository): CF_DB_PASSWORD_GUARD, CF_DB_PASSWORD_OWNER, CF_DB_PASSWORD_ADMIN,
CF_DB_PASSWORD_ANALYST, CF_DB_PASSWORD_AUTH (at least 16 characters each).
The setup connection (an account allowed to CREATE USER, e.g. root) and the host part of
the accounts follow app/config.py: CF_SETUP_USER / CF_SETUP_PASSWORD, CF_DB_HOST / CF_DB_PORT
or CF_DB_SOCKET (auto-detected on Linux and macOS), CF_DB_ACCOUNT_HOST (default localhost).
Running it again changes the passwords to the current values and re-applies the roles.
Passwords are sent as query parameters, never printed or put on a command line.
"""
import argparse
import os
import sys
import mysql.connector

ACCOUNTS = {           # login -> role (roles.sql)
    'cf_guard': 'r_guard',
    'cf_owner': 'r_owner',
    'cf_admin': 'r_admin',
    'cf_analyst': 'r_analyst',
    'cf_auth': 'r_auth',
}
MIN_PASSWORD = 16
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: connection settings from env or .env)
from config import load_dotenv  # noqa: E402,F401  (kept importable from here)


def passwords_from_env():
    out, missing = {}, []
    for login in ACCOUNTS:
        var = 'CF_DB_PASSWORD_' + login[3:].upper()
        pw = os.environ.get(var, '')
        if len(pw) < MIN_PASSWORD:
            missing.append(var)
        out[login] = pw
    if missing:
        raise SystemExit('missing or shorter than %d characters: %s' % (MIN_PASSWORD, ', '.join(missing)))
    return out


def setup_connection():
    """The setup account (CF_SETUP_USER / CF_SETUP_PASSWORD) on the configured server."""
    return config.connect(database_name=None)


def create_accounts(conn, passwords, host=None, replace=False):
    """passwords: login -> password. Logins are fixed names, so only passwords are parameters.
    Existing cf_* accounts stop the run, unless replace=True (their passwords are then reset)."""
    host = host or config.account_host()
    cur = conn.cursor()
    try:
        cur.execute("SELECT User, Host FROM mysql.user WHERE User IN (%s,%s,%s,%s,%s) AND Host=%s",
                    (*ACCOUNTS.keys(), host))
        rows = cur.fetchall()
    except Exception as exc:
        cur.close()
        raise SystemExit('Cannot safely inspect existing application accounts; refusing to modify credentials.') from exc
    if rows is None:
        cur.close()
        raise SystemExit('Application account metadata inspection was inconclusive; refusing account changes.')
    if rows and not replace:
        found = ', '.join(f"'{row[0]}'@'{row[1]}'" for row in rows)
        cur.close()
        raise SystemExit('Existing managed application accounts found: ' + found + '. Refusing to modify any account.')
    for login, role in ACCOUNTS.items():
        acct = f"'{login}'@'{host}'"
        cur.execute(f"CREATE USER IF NOT EXISTS {acct} IDENTIFIED BY %s", (passwords[login],))
        cur.execute(f"ALTER USER {acct} IDENTIFIED BY %s", (passwords[login],))
        cur.execute(f"GRANT {role} TO {acct}")
        cur.execute(f"SET DEFAULT ROLE {role} TO {acct}")
    cur.close()


def drop_accounts(conn, host=None):
    host = host or config.account_host()
    cur = conn.cursor()
    for login in ACCOUNTS:
        cur.execute(f"DROP USER IF EXISTS '{login}'@'{host}'")
    cur.close()


def main():
    ap = argparse.ArgumentParser(description='Create the cf_* MySQL accounts from .env.')
    ap.add_argument('--replace', action='store_true', help='reset the passwords of existing cf_* accounts')
    a = ap.parse_args()
    load_dotenv()
    pw = passwords_from_env()
    conn = setup_connection()
    create_accounts(conn, pw, replace=a.replace)
    conn.close()
    print('accounts ready:', ', '.join(ACCOUNTS))


if __name__ == '__main__':
    sys.exit(main())
