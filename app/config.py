"""Where the database is and how to reach it — one place for the app, the tests, the tools
and the simulator, on Linux, macOS and Windows.

Settings come from the environment, or from .env at the repository root (existing
environment variables win). None of them is required for a default local install:

    CF_DB_HOST, CF_DB_PORT   use TCP (default port 3306)
    CF_DB_SOCKET             use this Unix socket
    neither                  the first socket found among SOCKET_CANDIDATES (Debian / Ubuntu,
                             RHEL, macOS Homebrew and the macOS installer), else TCP 127.0.0.1:3306
                             (Windows has no Unix sockets, so it always ends up on TCP)
    CF_SETUP_USER / CF_SETUP_PASSWORD   the administrative account used by setup scripts and
                             tests (default root, no password)
    CF_DB_ACCOUNT_HOST       host part of the cf_* accounts (default localhost; use 127.0.0.1
                             or % if the app connects over TCP and MySQL resolves no host names)
The database name is fixed: campusflow (schema.sql drops and creates exactly that database,
and every SQL file does USE campusflow), so it is not configurable.
"""
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOCKET_CANDIDATES = (
    '/var/run/mysqld/mysqld.sock',     # Debian / Ubuntu
    '/run/mysqld/mysqld.sock',
    '/var/lib/mysql/mysql.sock',       # RHEL / Fedora
    '/tmp/mysql.sock',                 # macOS (Homebrew, official installer)
    '/opt/homebrew/var/mysql/mysql.sock',
)
_loaded = False


def load_dotenv(path=os.path.join(REPO, '.env')):
    """Minimal .env reader (KEY=VALUE lines, # comments, optional quotes). Runs once."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            value = value.strip()
            if value[:1] in ('"', "'") and value[-1:] == value[:1]:
                value = value[1:-1]
            if value:
                os.environ.setdefault(key.strip(), value)


def connection_kwargs():
    """host/port or unix_socket for mysql.connector, following the rules above."""
    load_dotenv()
    if os.environ.get('CF_DB_HOST'):
        return dict(host=os.environ['CF_DB_HOST'], port=int(os.environ.get('CF_DB_PORT') or 3306))
    sock = os.environ.get('CF_DB_SOCKET')
    if sock:
        return dict(unix_socket=sock)
    for candidate in SOCKET_CANDIDATES:
        if os.path.exists(candidate):
            return dict(unix_socket=candidate)
    return dict(host='127.0.0.1', port=int(os.environ.get('CF_DB_PORT') or 3306))


DATABASE = 'campusflow'


def database():
    return DATABASE


def setup_credentials():
    """(user, password) of the administrative account for setup scripts and tests."""
    load_dotenv()
    return os.environ.get('CF_SETUP_USER', 'root'), os.environ.get('CF_SETUP_PASSWORD', '')


def account_host():
    load_dotenv()
    return os.environ.get('CF_DB_ACCOUNT_HOST', 'localhost')


def connect(user=None, password=None, database_name='default', **extra):
    """mysql.connector connection. Without user / password: the setup account.
    database_name=None connects without selecting a database."""
    import mysql.connector
    if user is None:
        user, password = setup_credentials()
    kw = dict(user=user, **connection_kwargs(), **extra)
    if password:
        kw['password'] = password
    db = database() if database_name == 'default' else database_name
    if db:
        kw['database'] = db
    return mysql.connector.connect(**kw)


def mysql_cli_args():
    """Arguments for the mysql command-line client matching connection_kwargs()
    (the password goes through the MYSQL_PWD variable, never the command line)."""
    user, _pw = setup_credentials()
    kw = connection_kwargs()
    args = ['-u', user]
    if 'unix_socket' in kw:
        args += ['--socket', kw['unix_socket']]
    else:
        args += ['-h', kw['host'], '-P', str(kw['port'])]
    return args


if __name__ == '__main__':
    # `python3 app/config.py mysql-args` prints the client arguments (used by run_all_tests.sh)
    import sys
    if sys.argv[1:] == ['mysql-args']:
        print(' '.join(mysql_cli_args()))
    else:
        user, _ = setup_credentials()
        print(f'connection: {connection_kwargs()}  setup user: {user}  database: {database()}  '
              f'account host: {account_host()}')
