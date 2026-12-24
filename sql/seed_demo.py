"""Demo data for the web app and the presentation: 5 web accounts, vehicles, cards, permits
and guest passes. All names, plates, card numbers and telephone numbers are invented.

    python3 sql/seed_demo.py          # after README step 1 (fresh database, roles, accounts)

Needs in .env: the keys of app/crypto.py (the web app must use the same ones, or it will not
find these plates and cards) and CF_DEMO_PASSWORD (at least 8 characters), the web password of
the five accounts. It connects with the setup account, but vehicles, permits and guest passes
go through the real procedures, as the demo admin and guard, so the audit log is realistic.
Run it once per database: a second run stops and changes nothing. run_all_tests.sh rebuilds the
database, so run this again after the tests. Guest passes last --pass-days days (default 7).
"""
import argparse
import datetime
import os
import sys

import bcrypt

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app'))
import config  # noqa: E402
import crypto  # noqa: E402

DOMAIN = '@demo.campusflow.invalid'
# username, role, person type, name, phone
ACCOUNTS = [
    ('demo.admin', 'ADMIN', 'FACULTY_STAFF', 'Demo Admin', '0900000001'),
    ('demo.guard', 'GUARD', 'FACULTY_STAFF', 'Demo Guard', '0900000002'),
    ('demo.analyst', 'ANALYST', 'FACULTY_STAFF', 'Demo Analyst', '0900000003'),
    ('demo.owner1', 'OWNER', 'STUDENT', 'Demo Owner One', '0900000004'),
    ('demo.owner2', 'OWNER', 'FACULTY_STAFF', 'Demo Owner Two', '0900000005'),
]
CARDS = {'demo.owner1': '04:DE:00:00:00:00:01', 'demo.owner2': '04:DE:00:00:00:00:02'}
# owner, plate, type, permit (days from today: start, end; end None = open-ended)
VEHICLES = [
    ('demo.owner1', '29X1-000.01', 'MOTORCYCLE', (-30, 150)),
    ('demo.owner1', '30X-000.02', 'CAR', (-30, 150)),
    ('demo.owner2', '30X-000.03', 'CAR', (-30, None)),
    ('demo.owner2', '29X1-000.04', 'MOTORCYCLE', (-200, -10)),       # expired: entry is refused
]
# visitor, plate, vehicle type, guest type
GUESTS = [
    ('Demo Visitor', '30X-000.05', 'CAR', 'VISITOR', '0900000006'),
    ('Demo Delivery', '29X1-000.06', 'MOTORCYCLE', 'DELIVERY', None),
]


def call(conn, proc, args, actor):
    """One procedure call for a user, like the backend: sets and clears @app_user_id."""
    cur = conn.cursor()
    cur.execute("SET @app_user_id = %s", (actor,))
    try:
        return cur.callproc(proc, args)
    finally:
        conn.rollback()                    # the procedures commit by themselves
        cur.execute("SET @app_user_id = NULL")
        cur.close()


def main():
    ap = argparse.ArgumentParser(description='CampusFlow demo data')
    ap.add_argument('--pass-days', type=int, default=7, help='validity of the guest passes (default 7)')
    args = ap.parse_args()
    if args.pass_days < 1:
        ap.error('--pass-days must be at least 1')
    config.load_dotenv()
    keys = crypto.load_keys()
    password = os.environ.get('CF_DEMO_PASSWORD', '').encode()
    if not 8 <= len(password) <= 72:       # bcrypt uses at most 72 bytes
        raise SystemExit('set CF_DEMO_PASSWORD in .env (8 to 72 characters)')

    conn = config.connect()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM app_users WHERE username IN (%s)" % ','.join(['%s'] * len(ACCOUNTS)),
                [a[0] for a in ACCOUNTS])
    if cur.fetchone()[0]:
        raise SystemExit('demo data is already there; rebuild the database (README step 1) to start again')
    cur.execute("SELECT NOW()")
    now = cur.fetchone()[0]
    today = now.replace(hour=0, minute=0, second=0)
    cur.execute("SELECT name, person_type_id FROM person_types")
    ptype = dict(cur.fetchall())
    cur.execute("SELECT name, vehicle_type_id FROM vehicle_types")
    vtype = dict(cur.fetchall())

    # people, accounts and cards: one transaction, audited as the system actor
    user, person = {}, {}
    for name, role, pt, full_name, phone in ACCOUNTS:
        cur.execute("INSERT INTO persons (person_type_id, full_name, email, phone_enc) VALUES (%s,%s,%s,%s)",
                    (ptype[pt], full_name, name + DOMAIN, crypto.phone_enc(keys, phone)))
        person[name] = cur.lastrowid
        cur.execute("INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,%s,%s)",
                    (person[name], name, bcrypt.hashpw(password, bcrypt.gensalt()).decode(), role))
        user[name] = cur.lastrowid
    for name, uid in CARDS.items():
        cur.execute("INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s,%s)",
                    (person[name], crypto.card_hmac(keys, uid)))
    conn.commit()

    admin, guard = user['demo.admin'], user['demo.guard']
    for owner, plate, vt, (start, end) in VEHICLES:
        vehicle = call(conn, 'sp_register_vehicle',
                       (admin, person[owner], vtype[vt], *crypto.plate_columns(keys, plate), None), admin)[6]
        call(conn, 'sp_issue_permit',
             (admin, vehicle, today + datetime.timedelta(days=start),
              None if end is None else today + datetime.timedelta(days=end), None), admin)
    until = now + datetime.timedelta(days=args.pass_days)
    for visitor, plate, vt, gt, phone in GUESTS:
        call(conn, 'sp_issue_guest_pass',
             (guard, *crypto.plate_columns(keys, plate), vtype[vt], ptype[gt], visitor,
              crypto.phone_enc(keys, phone, 'guest_passes.visitor_phone_enc'), until, None, None), guard)
    cur.close()
    conn.close()

    print('web accounts (password: CF_DEMO_PASSWORD):')
    for name, role, *_ in ACCOUNTS:
        print(f'  {name:13} {role:8} {"card " + CARDS[name] if name in CARDS else ""}'.rstrip())
    print('vehicles:')
    for owner, plate, vt, (start, end) in VEHICLES:
        state = 'EXPIRED permit' if end is not None and end <= 0 else 'valid permit'
        print(f'  {plate:12} {vt:10} {owner}  {state}')
    print(f'guest passes, valid until {until:%Y-%m-%d %H:%M}, one entry each:')
    for visitor, plate, vt, gt, _ in GUESTS:
        print(f'  {plate:12} {vt:10} {gt}')


if __name__ == '__main__':
    main()
