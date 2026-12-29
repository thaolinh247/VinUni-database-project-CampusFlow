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


def main():
    ap = argparse.ArgumentParser(description='Set up CampusFlow with demo data.')
    ap.add_argument('--reset', action='store_true', help='drop an existing campusflow database first')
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
        print('  sql/' + name)
        with open(os.path.join(ROOT, 'sql', name), 'rb') as f:
            subprocess.run([*client, *database], stdin=f, env=env, stdout=subprocess.DEVNULL, check=True)

    def script(path, *args):
        print('  ' + path)
        subprocess.run([sys.executable, os.path.join(ROOT, path), *args], env=env, check=True)

    try:
        sql('schema.sql')
        sql('seed_minimal.sql')
        for name in ('procedures', 'jobs', 'triggers', 'views', 'roles'):    # roles.sql last
            sql(name + '.sql', 'campusflow')
        script('sql/create_accounts.py')
        if not a.no_history:                        # before any gate event exists
            script('sim/generate_history.py', '--events', '10000', '--end', f'{now:%Y-%m-%d %H:%M}')
        script('sql/seed_demo.py')
        sql('indexes.sql', 'campusflow')
        sql('events.sql', 'campusflow')
    except subprocess.CalledProcessError as e:
        raise SystemExit(f'Stopped: the last step failed (exit code {e.returncode}). '
                         'Fix the error above, then run again with --reset.')
    print('\nReady. Start the web app:  python3 app/web.py\n'
          'Open http://127.0.0.1:5000 and log in as demo.admin, demo.guard, demo.owner1 or demo.analyst.\n'
          'Password: CF_DEMO_PASSWORD in .env')


if __name__ == '__main__':
    main()
