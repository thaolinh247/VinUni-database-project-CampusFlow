"""One command from a clone to a working demo: .env, database, accounts, twelve months of
synthetic traffic, demo data and report indexes. The steps are those of README "How to Run".

    pip install -r requirements.txt
    python3 setup_demo.py              # stops if the database `campusflow` already exists
    python3 setup_demo.py --reset      # drops it and builds it again
    python3 app/web.py

Values already in .env are kept; empty keys and passwords are filled with random ones. The MySQL
setup account comes from CF_SETUP_USER / CF_SETUP_PASSWORD; if the login fails, the script asks for
the password and does not store it. Needs the `mysql` client on the PATH.
"""
import argparse
import base64
import getpass
import os
import re
import secrets
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(ROOT, '.env')
sys.path.insert(0, os.path.join(ROOT, 'app'))


def fill_env():
    """Create .env from .env.example if needed and fill the empty secrets. Returns the names filled."""
    if not os.path.exists(ENV):
        shutil.copyfile(ENV + '.example', ENV)
        os.chmod(ENV, 0o600)
    with open(ENV, encoding='utf-8') as f:
        text = f.read()
    new = {name: base64.b64encode(os.urandom(32)).decode()
           for name in ('CF_HMAC_PLATE_KEY', 'CF_HMAC_CARD_KEY', 'CF_HMAC_CODE_KEY', 'CF_ENC_KEY')}
    new.update({'CF_DB_PASSWORD_' + role: secrets.token_urlsafe(24)
                for role in ('GUARD', 'OWNER', 'ADMIN', 'ANALYST', 'AUTH')})
    new.update(CF_ENC_KEY_ID='1', FLASK_SECRET_KEY=secrets.token_hex(32),
               CF_DEMO_PASSWORD=secrets.token_urlsafe(9))
    filled = []
    for name, value in new.items():
        if re.search(rf'(?m)^{name}=[ \t]*\S', text):
            continue
        text, found = re.subn(rf'(?m)^{name}=.*$', lambda _m: f'{name}={value}', text, count=1)
        if not found:
            text = text.rstrip('\n') + f'\n{name}={value}\n'
        filled.append(name)
    if filled:
        with open(ENV, 'w', encoding='utf-8') as f:
            f.write(text)
    return filled


def connect(config):
    import mysql.connector
    try:
        return config.connect(database_name=None)
    except mysql.connector.Error as e:
        if e.errno not in (1045, 1698):             # not a login problem
            raise SystemExit(f'Cannot reach MySQL ({config.connection_kwargs()}): {e.msg}\n'
                             'Start the server, or set CF_DB_HOST / CF_DB_PORT in .env.')
    os.environ['CF_SETUP_PASSWORD'] = getpass.getpass(f'MySQL password of {config.setup_credentials()[0]}: ')
    try:
        return config.connect(database_name=None)
    except mysql.connector.Error as e:
        raise SystemExit(f'Login failed: {e.msg}')


MANAGED_ROLES = ('r_guard', 'r_owner', 'r_admin', 'r_analyst', 'r_auth')
MANAGED_ACCOUNTS = ('cf_definer', 'cf_guard', 'cf_owner', 'cf_admin', 'cf_analyst', 'cf_auth')


def preflight_managed_objects(conn, account_host):
    """Fail closed if setup would alter any pre-existing managed account or role."""
    names = MANAGED_ROLES + MANAGED_ACCOUNTS
    placeholders = ','.join(['%s'] * len(names))
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT User, Host FROM mysql.user WHERE User IN ({placeholders})", names)
        rows = cur.fetchall()
        cur.close()
    except Exception as exc:
        raise SystemExit('Cannot safely inspect managed MySQL accounts and roles; metadata access '
                         'is required before setup. No database changes were made.') from exc
    if rows is None:
        raise SystemExit('Managed-account metadata inspection was inconclusive; setup stopped before changes.')
    found = set()
    for row in rows:
        try:
            user, host = row[0], row[1]
        except (TypeError, IndexError, KeyError):
            raise SystemExit('Managed-account metadata inspection returned an invalid result; setup stopped.')
        if user in MANAGED_ROLES:
            found.add(f'role {user}')
        elif user == 'cf_definer' and host == 'localhost':
            found.add("account 'cf_definer'@'localhost'")
        elif user in MANAGED_ACCOUNTS and host == account_host:
            found.add(f"account '{user}'@'{host}'")
    if found:
        raise SystemExit('Fresh setup requires a MySQL server without these managed objects: '
                         + ', '.join(sorted(found)) + '. No existing account, role, grant, or password was changed.')


def main():
    ap = argparse.ArgumentParser(description='Set up CampusFlow with demo data.')
    ap.add_argument('--reset', action='store_true', help='drop an existing campusflow database, with all its data, and rebuild it and the cf_* accounts')
    ap.add_argument('--no-history', action='store_true', help='skip the synthetic traffic')
    a = ap.parse_args()
    if not shutil.which('mysql'):
        raise SystemExit('The mysql client is not on the PATH. With the macOS installer: '
                         'export PATH=/usr/local/mysql/bin:$PATH')

    filled = fill_env()
    print('.env: filled ' + ', '.join(filled) if filled else '.env: complete')
    import config
    config.load_dotenv()

    cn = connect(config)
    if not a.reset:              # --reset is the explicit request to rebuild, accounts included
        preflight_managed_objects(cn, config.account_host())
    cur = cn.cursor()
    cur.execute("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name = 'campusflow'")
    exists = cur.fetchone()[0]
    cur.execute('SELECT TIMESTAMPDIFF(MINUTE, UTC_TIMESTAMP(), NOW()), NOW()')
    offset, now = cur.fetchone()
    cn.close()
    if exists and not a.reset:
        raise SystemExit('The database campusflow already exists. Nothing was changed in MySQL.\n'
                         'Run again with --reset to drop it, with all its data, and build a new one.')
    if offset != 420:
        print("Warning: the MySQL server does not run in campus time (time_zone = '+07:00'); "
              'policies compare its clock with local opening hours.')

    env = dict(os.environ, MYSQL_PWD=config.setup_credentials()[1] or '')
    client = ['mysql', *config.mysql_cli_args()]

    def sql(name, *database):
        stage = 'sql/' + name
        print('  ' + stage, flush=True)
        with open(os.path.join(ROOT, 'sql', name), 'rb') as f:
            try: subprocess.run([*client, *database], stdin=f, env=env, stdout=subprocess.DEVNULL, check=True)
            except subprocess.CalledProcessError as e: raise RuntimeError(f'{stage} failed (exit {e.returncode})') from e

    def script(path, *args):
        print('  ' + path, flush=True)
        try: subprocess.run([sys.executable, os.path.join(ROOT, path), *args], env=env, check=True)
        except subprocess.CalledProcessError as e: raise RuntimeError(f'{path} failed (exit {e.returncode})') from e

    try:
        sql('schema.sql')
        sql('seed_minimal.sql')
        # Phase A adds columns referenced by the base stored procedures.
        script('sql/apply_parking_policy.py', 'apply')
        sql('procedures.sql', 'campusflow')
        sql('triggers.sql', 'campusflow')
        sql('jobs.sql', 'campusflow')
        sql('views.sql', 'campusflow')
        sql('parking_policy_phase_b.sql', 'campusflow')
        sql('roles.sql', 'campusflow')
        script('sql/create_accounts.py', *(['--replace'] if a.reset else []))
        if not a.no_history:                        # before any gate event exists
            script('sim/generate_history.py', '--events', '10000', '--end', f'{now:%Y-%m-%d %H:%M}')
        script('sql/seed_demo.py')
        sql('indexes.sql', 'campusflow')
        event_conn = config.connect(database_name=None)
        cur = event_conn.cursor()
        cur.execute("SELECT @@GLOBAL.event_scheduler")
        scheduler = cur.fetchone()
        cur.close()
        event_conn.close()
        if not scheduler or str(scheduler[0]).upper() != 'ON':
            raise RuntimeError('event_scheduler is OFF; enable it separately before deploying events (setup did not change it)')
        sql('events.sql', 'campusflow')
        sql('parking_policy_events.sql', 'campusflow')
    except (subprocess.CalledProcessError, RuntimeError) as e:
        raise SystemExit(f'Setup stopped at {e}. Inspect the database state before deciding how to recover; setup did not resume or clean up.')
    print('\nReady. Start the web app:  python3 app/web.py\n'
          'Open http://127.0.0.1:5000 and log in as demo.admin, demo.guard, demo.owner1 or demo.analyst.\n'
          'Password: CF_DEMO_PASSWORD in .env')


if __name__ == '__main__':
    main()
