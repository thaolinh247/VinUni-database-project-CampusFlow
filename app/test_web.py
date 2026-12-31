"""Web tests: the guard pages, the owner's QR codes, admin lists and the security rules every page must follow (app/web.py).

Runs the real Flask app through its test client, with the real cf_* accounts, created for the
run with random passwords and dropped at the end (like sql/test_permissions.py; needs
CF_TEST_ACCOUNTS=recreate when cf_* accounts already exist). Keys are random too.
W1 and W2 walk over every route of the app, so pages added later are covered without a change
here, as long as their path starts with the role: /admin, /guard, /owner or /analyst.

    CF_TEST_ACCOUNTS=recreate python3 app/test_web.py     # fresh database with roles.sql loaded
"""
import base64
import os
import re
import secrets
import sys
import warnings
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), 'sql')]
warnings.filterwarnings('ignore', category=DeprecationWarning)
import bcrypt  # noqa: E402
from sec_testlib import *  # noqa: E402,F401,F403
from create_accounts import ACCOUNTS, create_accounts, drop_accounts  # noqa: E402

PW = {login: secrets.token_urlsafe(24) for login in ACCOUNTS}
os.environ.update({'CF_DB_PASSWORD_' + login[3:].upper(): pw for login, pw in PW.items()})
os.environ.update({name: base64.b64encode(os.urandom(32)).decode() for name in
                   ('CF_HMAC_PLATE_KEY', 'CF_HMAC_CARD_KEY', 'CF_HMAC_CODE_KEY', 'CF_ENC_KEY')},
                  CF_ENC_KEY_ID='1', CF_ENC_OLD_KEYS='', FLASK_SECRET_KEY=secrets.token_hex(32))
os.environ.pop('FLASK_DEBUG', None)

suite = Suite()
test = suite.test
ROLES = ('ADMIN', 'GUARD', 'OWNER', 'ANALYST')
WEB_PW = 'a-test-password'
WEB_HASH = bcrypt.hashpw(WEB_PW.encode(), bcrypt.gensalt(4)).decode()
web = None                       # imported in main(), once the accounts exist
_serial = iter(range(10001, 99999))


# ---------------------------------------------------------------- fixtures

def account(c, role, name='Test person'):
    pid = ex(c, "INSERT INTO persons (person_type_id, full_name, email) VALUES (%s,%s,%s)",
             (FACULTY_STAFF, name, uid('p') + '@test.invalid'))
    username = uid('web')
    ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,%s,%s)",
       (pid, username, WEB_HASH, role))
    return username, pid


def browser(username=None):
    b = web.app.test_client()
    if username:
        r = b.post('/login', data={'username': username, 'password': WEB_PW})
        eq(r.status_code, 302, 'login')
    return b


def in_days(n):
    return (datetime.now() + timedelta(days=n)).strftime('%Y-%m-%dT%H:%M')


def new_plate():
    return f'30X-{next(_serial)}'


def owned_vehicle(c):
    """(plate, card UID) of a registered vehicle with a permit, stored with the app's keys."""
    adm, plate, card = admin(c), new_plate(), secrets.token_hex(7)
    pid = person(c)
    ex(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s,%s)", (pid, web.crypto.card_hmac(web.KEYS, card)))
    vid = call(c, 'sp_register_vehicle', adm, pid, CAR, *web.crypto.plate_columns(web.KEYS, plate), None)[6]
    call(c, 'sp_issue_permit', adm, vid, None, None, None)
    return plate, card


def scan(b, lane, plate, rid=None, **fields):
    data = {'lane_id': lane, 'plate': plate, 'request_id': rid or secrets.token_hex(16), 'action': 'scan'}
    r = b.post('/guard/gate', data={**data, **fields})
    eq(r.status_code, 200, 'gate page')
    return re.sub(r'\s+', ' ', re.search(r'role="status">(.*?)<div class="row', r.text, re.S).group(1))


def routes(method):
    # index ('/') is public: it only redirects to the login page
    for rule in web.app.url_map.iter_rules():
        if method in rule.methods and rule.endpoint not in ('static', 'index', 'login', 'logout'):
            yield rule.endpoint, re.sub(r'<[^>]+>', '1', rule.rule)


# ---------------------------------------------------------------- every page

@test('W1 every page and form needs a login')
def _(c):
    n = 0
    for method in ('GET', 'POST'):
        for _name, path in routes(method):
            r = browser().open(path, method=method)
            check(r.status_code == 302 and r.location.endswith('/login'), f'{method} {path}: {r.status_code}')
            n += 1
    check(n >= 15, f'only {n} routes seen')


@test('W2 every page and form of one role is refused (403) to the other three')
def _(c):
    who = {role: browser(account(c, role)[0]) for role in ROLES}
    for method in ('GET', 'POST'):
        for _name, path in routes(method):
            owner = path.split('/')[1].upper()
            if owner == 'DASHBOARD':             # sends each role to its own home page
                continue
            if path == '/parking-policy':        # the notice is for every signed-in role
                if method == 'GET':
                    for role in ROLES:
                        eq(who[role].get(path).status_code, 200, f'{role} {path}')
                continue
            check(owner in ROLES, f'{path}: start the path with the role, so that this test can check it')
            for role in ROLES:
                if role != owner:
                    eq(who[role].open(path, method=method).status_code, 403, f'{role} {method} {path}')


@test('W3 a form sent from another site is refused and changes nothing; the own site is accepted')
def _(c):
    b = browser(account(c, 'ADMIN')[0])
    form = {'full_name': 'x', 'phone': '', 'person_type_id': FACULTY_STAFF}
    for headers in ({'Origin': 'https://evil.example'}, {'Origin': 'null'}, {'Referer': 'https://evil.example/x'}):
        email = uid('csrf') + '@test.invalid'
        eq(b.post('/admin/persons', data={**form, 'email': email}, headers=headers).status_code, 403, str(headers))
        eq(q1(c, "SELECT COUNT(*) FROM persons WHERE email = %s", (email,)), 0, 'rows')
    email = uid('own') + '@test.invalid'
    b.post('/admin/persons', data={**form, 'email': email}, headers={'Origin': 'http://localhost'})
    eq(q1(c, "SELECT COUNT(*) FROM persons WHERE email = %s", (email,)), 1, 'own site')


@test('A1 admin adds and edits a person; a blank name or a bad email gives a message and changes nothing')
def _(c):
    b = browser(account(c, 'ADMIN')[0])
    email = uid('a1') + '@test.invalid'
    form = {'full_name': 'An Test', 'email': email, 'phone': '', 'person_type_id': FACULTY_STAFF}
    check('Person added' in b.post('/admin/persons', data=form, follow_redirects=True).text, 'add')
    pid = q1(c, "SELECT person_id FROM persons WHERE email = %s", (email,))
    edit = {**form, 'full_name': 'An Edited', 'status': 'ACTIVE'}
    check('Saved' in b.post(f'/admin/persons/{pid}', data=edit, follow_redirects=True).text, 'edit')
    for bad, message in (({'full_name': '   '}, 'Full name is required'),
                         ({'email': 'not-an-email'}, 'Enter a valid email address')):
        for path in ('/admin/persons', f'/admin/persons/{pid}'):
            r = b.post(path, data={**edit, **bad}, follow_redirects=True)
            check(message in r.text, f'{path} {bad}')
    c.rollback()
    eq(q(c, "SELECT full_name, email FROM persons WHERE person_id = %s", (pid,)), [('An Edited', email)], 'row')


@test('A2 vehicle list: sorts both ways by each column, keeps the filter, ignores an unknown sort column')
def _(c):
    adm = admin(c)
    # a type of its own: the list shows 50 rows a page, and earlier suites leave more vehicles than that
    vtype = ex(c, "INSERT INTO vehicle_types (name) VALUES (%s)", (uid('A2'),))
    vids = {}
    for owner in ('ZZ Test', 'AA Test', 'MM Test'):
        pid = ex(c, "INSERT INTO persons (person_type_id, full_name, email) VALUES (%s,%s,%s)",
                 (FACULTY_STAFF, owner, uid('a2') + '@test.invalid'))
        vids[owner[:2]] = call(c, 'sp_register_vehicle', adm, pid, vtype,
                               *web.crypto.plate_columns(web.KEYS, new_plate()), None)[6]
    c.commit()
    b = browser(account(c, 'ADMIN')[0])

    def order(**args):
        r = b.get('/admin/vehicles', query_string={'vehicle_type_id': vtype, **args})
        eq(r.status_code, 200, str(args))
        ids = [int(x) for x in re.findall(r'<tr>\s*<td>(\d+)</td>', r.text)]
        return ''.join(k[0] for i in ids for k, v in vids.items() if v == i)

    eq(order(sort='owner'), 'AMZ', 'owner up')
    eq(order(sort='owner', dir='desc'), 'ZMA', 'owner down')
    eq(order(sort='id'), 'ZAM', 'id up')
    for args in ({}, {'sort': 'p.email; DROP TABLE x', 'dir': 'asc'}):
        eq(order(**args), 'MAZ', f'default order {args}')
    for col in ('plate', 'type', 'status'):
        eq(sorted(order(sort=col)), ['A', 'M', 'Z'], col)
    eq(order(sort='owner', vehicle_type_id=MOTORCYCLE), '', 'filter kept')



@test('A3 permits and blacklist: filter by plate and state, sort both ways, ignore an unknown sort column')
def _(c):
    adm = admin(c)
    b = browser(account(c, 'ADMIN')[0])
    plates = [owned_vehicle(c)[0] for _ in range(2)]
    vids = [q1(c, "SELECT vehicle_id FROM vehicles WHERE plate_hmac = %s", (web.crypto.plate_hmac(web.KEYS, p),))
            for p in plates]
    permits = [q1(c, "SELECT permit_id FROM permits WHERE vehicle_id = %s", (v,)) for v in vids]
    call(c, 'sp_set_permit_status', adm, permits[0], 'SUSPENDED')
    # SYSDATE(), not NOW(): the test connection runs on a fixed clock, the web app on the real one.
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'open ban', SYSDATE())", (vids[0],))
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from, valid_until) VALUES "
          "(%s, 'old ban', SYSDATE() - INTERVAL 3 DAY, SYSDATE() - INTERVAL 1 DAY)", (vids[0],))
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES "
          "(%s, 'later ban', SYSDATE() + INTERVAL 1 DAY)", (vids[1],))

    def ids(path, plate=None, **query):
        if plate:                          # like the form: POST, then the list with a vehicle id
            r = b.post('/admin/plate-search', data={'list': path.split('/')[-1], 'plate': plate, **query},
                       follow_redirects=True)
        else:
            r = b.get(path, query_string=query)
        eq(r.status_code, 200, f'{path} {query}')
        return [int(x) for x in re.findall(r'data-row-id="(\d+)"', r.text)]

    eq(ids('/admin/permits', plate=plates[0]), [permits[0]], 'permit by plate')
    eq(ids('/admin/permits', plate=plates[0], status='ACTIVE'), [], 'permit by plate and status')
    suspended = ids('/admin/permits', status='SUSPENDED')
    check(permits[0] in suspended and permits[1] not in suspended, 'permit by status')

    bans = {r[1]: r[0] for r in q(c, "SELECT blacklist_id, reason FROM blacklist WHERE vehicle_id IN (%s, %s)", vids)}
    eq(sorted(ids('/admin/blacklist', plate=plates[0])), sorted([bans['open ban'], bans['old ban']]), 'bans by plate')
    for state, reason in (('current', 'open ban'), ('ended', 'old ban'), ('scheduled', 'later ban')):
        found = ids('/admin/blacklist', state=state)
        check(set(found) & set(bans.values()) == {bans[reason]}, f'{state} bans')

    for path, columns in (('/admin/permits', ('id', 'plate', 'owner', 'from', 'until', 'status')),
                          ('/admin/blacklist', ('id', 'plate', 'reason', 'from', 'until'))):
        for col in columns:
            for direction in ('asc', 'desc'):
                ids(path, sort=col, dir=direction)
        up, down = ids(path, sort='id', dir='asc'), ids(path, sort='id', dir='desc')
        check(up == sorted(up) and down == sorted(down, reverse=True), f'{path} sorted by id')
        last = ids(path, plate=plates[0], sort='until', dir='desc')[0]
        check(last in (permits[0], bans['open ban']), f'{path}: no end date sorts as the latest')
        eq(ids(path, sort='1; DROP TABLE permits'), down, f'{path} unknown sort column -> newest first')


@test('A4 plate search: a bad or unknown plate gives an empty list and a message; no plate in any URL')
def _(c):
    b = browser(account(c, 'ADMIN')[0])
    plate = owned_vehicle(c)[0]
    vid = q1(c, "SELECT vehicle_id FROM vehicles WHERE plate_hmac = %s", (web.crypto.plate_hmac(web.KEYS, plate),))
    ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'A4', SYSDATE())", (vid,))
    for name, empty in (('vehicles', 'No vehicles found'), ('permits', 'No permits found'),
                        ('blacklist', 'No bans found')):
        path = f'/admin/{name}'
        check(empty not in b.get(path).text, f'{name}: rows without a filter')

        def search(text, **fields):
            r = b.post('/admin/plate-search', data={'list': name, 'plate': text, **fields})
            eq(r.status_code, 302, f'{name} {text}')
            check(text not in r.location and 'plate=' not in r.location, f'plate in the URL: {r.location}')
            return r.location, b.get(r.location).text

        for text, message in (('???', 'invalid plate format'), (new_plate(), 'No vehicle has this plate')):
            url, page = search(text)
            check(message in page and empty in page, f'{name} {text}: message and empty list')
            check(empty in b.get(url).text, f'{name} {text}: still empty after a reload')
        for bad in ('0', 'x', '-1', '99999999999999999999', '\u00b2'):
            check(empty in b.get(path, query_string={'vehicle': bad}).text, f'{name} vehicle={bad}')

        url, page = search(plate, sort='plate', dir='desc')
        check(url.startswith(path + '?') and f'vehicle={vid}' in url and 'sort=plate' in url, url)
        check(empty not in page and 'Showing 1\u20131 of 1' in page, f'{name}: one row')
        check(web.crypto.mask_plate(plate) in page and plate not in page, f'{name}: masked plate only')
        kept = b.post('/admin/plate-search', data={'list': name, 'plate': '', 'vehicle': vid})
        check(f'vehicle={vid}' in kept.location, f'{name}: changing another filter keeps the plate')
        check('vehicle=' not in b.post('/admin/plate-search', data={'list': name, 'plate': ''}).location, 'no filter')
    eq(b.post('/admin/plate-search', data={'list': 'persons', 'plate': plate}).status_code, 400, 'unknown list')


@test('A5 vehicles, permits and blacklist: pages show every row once, keep filter and order, and clamp the number')
def _(c):
    adm, size = admin(c), web.PAGE_SIZE
    vtype = ex(c, "INSERT INTO vehicle_types (name) VALUES (%s)", (uid('A5'),))
    pid = person(c)
    vid = 0
    for _i in range(size + 1):
        vid = call(c, 'sp_register_vehicle', adm, pid, vtype,
                   *web.crypto.plate_columns(web.KEYS, new_plate()), None)[6]
        call(c, 'sp_issue_permit', adm, vid, None, None, None)
        ex(c, "INSERT INTO blacklist (vehicle_id, reason, valid_from) VALUES (%s, 'A5', SYSDATE())", (vid,))
    c.commit()
    b = browser(account(c, 'ADMIN')[0])

    def walk(path, **query):
        """Row ids of every page, following the Next links."""
        seen, url = [], None
        while True:
            page = (b.get(url) if url else b.get(path, query_string=query)).text
            rows = [int(x) for x in re.findall(r'<tr(?: data-row-id="\d+")?>\s*<td>(\d+)</td>', page)]
            check(0 < len(rows) <= size, f'{path}: {len(rows)} rows on a page')
            seen += rows
            link = re.search(r'rel="next" href="([^"]+)"', page)
            if not link:
                return seen, page
            url = link.group(1).replace('&amp;', '&')

    seen, last = walk('/admin/vehicles', vehicle_type_id=vtype, sort='type', dir='asc')   # all equal: ties
    eq(len(seen), size + 1, 'filter kept on page 2')
    check(f'Showing {size + 1}\u2013{size + 1} of {size + 1}' in last and 'Page 2 of 2' in last, 'row numbers')
    for path, table, key in (('/admin/vehicles', 'vehicles', 'vehicle_id'), ('/admin/permits', 'permits', 'permit_id'),
                             ('/admin/blacklist', 'blacklist', 'blacklist_id')):
        expected = [r[0] for r in q(c, f"SELECT {key} FROM {table} ORDER BY {key}")]
        eq(walk(path, sort='id', dir='asc')[0], expected, f'{path}: every row once, in order')
    first = b.get('/admin/vehicles', query_string={'vehicle_type_id': vtype}).text
    for number, text in (('999', 'Page 2 of 2'), ('0', 'Page 1 of 2'), ('-1', 'Page 1 of 2'), ('x', 'Page 1 of 2'),
                         ('9' * 30, 'Page 1 of 2')):
        check(text in b.get('/admin/vehicles', query_string={'vehicle_type_id': vtype, 'page': number}).text,
              f'page={number}')
    check('rel="prev"' not in first and 'rel="next"' in first, 'links of the first page')


@test('A6 a wrong id or number in a URL never gives an error page: too long, or digits that are not ASCII')
def _(c):
    b = browser(account(c, 'ADMIN')[0])
    long, odd = '9' * 5000, ('\u00b2', '\u2460', '\u0663', '-1', '1.5', ' ', 'x', '99999999999')
    for path, names in (('/admin/vehicles', ('vehicle', 'vehicle_type_id', 'page')),
                        ('/admin/permits', ('vehicle', 'page')), ('/admin/blacklist', ('vehicle', 'page')),
                        ('/admin/persons', ('person_type_id',)),
                        ('/admin/policies', ('policy_id', 'person_type_id', 'vehicle_type_id', 'gate_id'))):
        for name in names:
            for value in (long, *odd):
                eq(b.get(path, query_string={name: value}).status_code, 200, f'{path} {name}={value[:12]!r}')
    for name in ('vehicles', 'permits', 'blacklist'):
        r = b.post('/admin/plate-search', data={'list': name, 'plate': '', 'vehicle': long, 'status': ''})
        eq(r.status_code, 302, f'{name} search')
        eq(b.get(r.location).status_code, 200, f'{name} after the search')


@test('P1 policy creation, validation, immutability, and deletion safeguards')
def _(c):
    username, _person_id = account(c, 'ADMIN')
    admin_id = q1(c, "SELECT user_id FROM app_users WHERE username = %s", (username,))
    b = browser(username)
    page = b.get('/admin/policies')
    eq(page.status_code, 200, 'admin policy list')
    check('Policy Management' in page.text and 'Create policy' in page.text, 'navigation/list')
    form = {'person_type_id': '', 'vehicle_type_id': '', 'gate_id': '', 'time_from': '', 'time_to': '',
            'action': 'ALLOW', 'priority': '27', 'max_dwell_minutes': '', 'status': 'ACTIVE'}
    bad = b.post('/admin/policies/new', data={**form, 'time_from': '08:00'}, follow_redirects=True)
    check('Enter both time bounds' in bad.text, 'unpaired time window')
    bad = b.post('/admin/policies/new', data={**form, 'action': 'DENY', 'max_dwell_minutes': '20'},
                 follow_redirects=True)
    check('only valid for ALLOW' in bad.text, 'dwell/action validation')
    bad = b.post('/admin/policies/new', data={**form, 'person_type_id': '255'}, follow_redirects=True)
    check('Related record not found' in bad.text, 'safe foreign-key message')

    created = b.post('/admin/policies/new', data=form, follow_redirects=True)
    match = re.search(r'Policy (\d+) created', created.text)
    check(match is not None, 'policy creation')
    policy_id = int(match.group(1))
    eq(q(c, "SELECT action, priority, status FROM access_policies WHERE policy_id = %s", (policy_id,)),
       [('ALLOW', 27, 'ACTIVE')], 'created values')
    eq(q(c, "SELECT changed_by, action FROM audit_logs WHERE table_name = 'access_policies' AND record_id = %s",
         (policy_id,)), [(admin_id, 'INSERT')], 'creation audit actor')
    eq(b.get(f'/admin/policies/{policy_id}/edit').status_code, 404, 'no rule edit route')
    check('permanently deletes an unused policy' in b.get(f'/admin/policies/{policy_id}/delete').text,
          'delete confirmation')
    deleted = b.post(f'/admin/policies/{policy_id}/delete', data={'confirmed': 'yes'}, follow_redirects=True)
    check(f'Policy {policy_id} deleted' in deleted.text, 'unused policy deleted')

    vehicle = registered(c)
    used_form = {**form, 'person_type_id': str(STUDENT), 'vehicle_type_id': str(MOTORCYCLE),
                 'priority': '65000', 'max_dwell_minutes': '90'}
    used_page = b.post('/admin/policies/new', data=used_form, follow_redirects=True)
    used_match = re.search(r'Policy (\d+) created', used_page.text)
    check(used_match is not None, 'used policy setup')
    used_id = int(used_match.group(1))
    result, _reason, _session = entry(c, MAIN_IN, vehicle.plate, card=vehicle.card)
    eq(result, 'ACCEPTED', 'entry using the policy')
    c.commit()
    eq(q1(c, "SELECT policy_id FROM parking_sessions WHERE vehicle_id = %s", (vehicle.vehicle,)),
       used_id, 'session references policy')
    blocked = b.get(f'/admin/policies/{used_id}/delete')
    check('cannot be deleted' in blocked.text, 'used policy confirmation')
    denied = b.post(f'/admin/policies/{used_id}/delete', data={'confirmed': 'yes'}, follow_redirects=True)
    check('has session history and cannot be deleted' in denied.text, 'backend blocks used deletion')
    eq(q(c, "SELECT action, priority, max_dwell_minutes FROM access_policies WHERE policy_id = %s",
         (used_id,)), [('ALLOW', 65000, 90)], 'used policy rule unchanged')
    confirm = b.get(f'/admin/policies/{used_id}/deactivate')
    check('Deactivate policy' in confirm.text, 'deactivation confirmation')
    done = b.post(f'/admin/policies/{used_id}/deactivate', data={'confirmed': 'yes'}, follow_redirects=True)
    check(f'Policy {used_id} deactivated' in done.text, 'deactivation')
    eq(q(c, "SELECT action, priority, max_dwell_minutes, status FROM access_policies WHERE policy_id = %s",
         (used_id,)), [('ALLOW', 65000, 90, 'INACTIVE')], 'status only changed')
    eq(q(c, "SELECT changed_by, action FROM audit_logs WHERE table_name = 'access_policies' AND record_id = %s "
             "ORDER BY audit_id", (used_id,)),
       [(admin_id, 'INSERT'), (admin_id, 'UPDATE')], 'audit actor on create and deactivation')


@test('P2 effective gate, filters, and policy sort orders')
def _(c):
    b = browser(account(c, 'ADMIN')[0])
    gate_id = q1(c, "SELECT gate_id FROM gate_lanes WHERE lane_id = %s", (MAIN_IN,))
    base = {'person_type_id': str(STUDENT), 'vehicle_type_id': str(CAR), 'action': 'ALLOW',
            'max_dwell_minutes': '', 'time_from': '', 'time_to': ''}
    global_page = b.post('/admin/policies/new',
                         data={**base, 'gate_id': '', 'priority': '11', 'status': 'INACTIVE'},
                         follow_redirects=True)
    direct_page = b.post('/admin/policies/new',
                         data={**base, 'gate_id': str(gate_id), 'priority': '22', 'status': 'ACTIVE'},
                         follow_redirects=True)
    other_gate_id = q1(c, "SELECT gate_id FROM gates WHERE gate_id <> %s ORDER BY gate_id LIMIT 1", (gate_id,))
    check(other_gate_id is not None, 'second gate fixture')
    other_page = b.post('/admin/policies/new',
                        data={**base, 'gate_id': str(other_gate_id), 'priority': '33', 'status': 'ACTIVE'},
                        follow_redirects=True)
    deny_page = b.post('/admin/policies/new',
                       data={**base, 'gate_id': '', 'action': 'DENY', 'priority': '44', 'status': 'INACTIVE'},
                       follow_redirects=True)
    gm = re.search(r'Policy (\d+) created', global_page.text)
    dm = re.search(r'Policy (\d+) created', direct_page.text)
    om = re.search(r'Policy (\d+) created', other_page.text)
    xm = re.search(r'Policy (\d+) created', deny_page.text)
    check(gm and dm and om and xm, 'policies created')
    global_id, direct_id, other_id, deny_id = (int(x.group(1)) for x in (gm, dm, om, xm))

    def ids(**query):
        response = b.get('/admin/policies', query_string=query)
        eq(response.status_code, 200, str(query))
        return [int(value) for value in re.findall(r'data-policy-id="(\d+)"', response.text)]

    effective = ids(gate_id=gate_id, person_type_id=STUDENT, vehicle_type_id=CAR, action='ALLOW')
    check(global_id in effective and direct_id in effective, 'gate includes direct and global policies')
    eq(ids(policy_id=global_id), [global_id], 'policy ID search')
    filtered = ids(gate_id=gate_id, person_type_id=STUDENT, vehicle_type_id=CAR,
                   action='ALLOW', status='INACTIVE')
    check(global_id in filtered and direct_id not in filtered, 'filters compose')
    denied = ids(person_type_id=STUDENT, vehicle_type_id=CAR, action='DENY', status='INACTIVE')
    check(deny_id in denied and global_id not in denied, 'action filter')
    priority_order = ids(gate_id=gate_id, person_type_id=STUDENT, vehicle_type_id=CAR,
                         action='ALLOW', sort='priority')
    check(priority_order.index(direct_id) < priority_order.index(global_id), 'priority descending')
    gate_order = ids(person_type_id=STUDENT, vehicle_type_id=CAR, action='ALLOW', sort='gate')
    check(gate_order.index(global_id) < gate_order.index(direct_id), 'global gate first')
    gate_names = dict(q(c, "SELECT gate_id, gate_name FROM gates WHERE gate_id IN (%s, %s)",
                        (gate_id, other_gate_id)))
    first, second = (direct_id, other_id) if gate_names[gate_id] < gate_names[other_gate_id] else (other_id, direct_id)
    check(gate_order.index(first) < gate_order.index(second), 'gate names alphabetical')
    id_order = ids(gate_id=gate_id, person_type_id=STUDENT, vehicle_type_id=CAR,
                   action='ALLOW', sort='id')
    check(id_order.index(global_id) < id_order.index(direct_id), 'policy ID ascending')
    for policy_id in (global_id, direct_id, other_id, deny_id):
        b.post(f'/admin/policies/{policy_id}/delete', data={'confirmed': 'yes'})


@test('G1 Admin gate creation, lane management, history, and audit attribution')
def _(c):
    username, _person_id = account(c, 'ADMIN')
    admin_id = q1(c, "SELECT user_id FROM app_users WHERE username = %s", (username,))
    b = browser(username)
    page = b.get('/admin/gates')
    eq(page.status_code, 200, 'gate management page')
    check('Gate and Lane Management' in page.text, 'gate navigation/page')

    created = b.post('/admin/gates', data={'gate_name': uid('Gate')}, follow_redirects=True)
    match = re.search(r'Gate (\d+) created with IN and OUT lanes', created.text)
    check(match is not None, 'gate created with defaults')
    gate_id = int(match.group(1))
    lanes = q(c, "SELECT lane_id, lane_name, direction, status FROM gate_lanes "
                 "WHERE gate_id = %s ORDER BY direction", (gate_id,))
    eq([(r[1], r[2], r[3]) for r in lanes], [('IN', 'IN', 'ACTIVE'), ('OUT', 'OUT', 'ACTIVE')],
       'exactly two active default lanes')
    in_lane, out_lane = next(r[0] for r in lanes if r[2] == 'IN'), next(r[0] for r in lanes if r[2] == 'OUT')
    eq(q(c, "SELECT changed_by, action FROM audit_logs WHERE table_name = 'gates' AND record_id = %s",
         (gate_id,)), [(admin_id, 'INSERT')], 'gate actor audit')
    eq(q(c, "SELECT changed_by, action FROM audit_logs WHERE table_name = 'gate_lanes' "
             "AND record_id IN (%s, %s) ORDER BY record_id", (in_lane, out_lane)),
       [(admin_id, 'INSERT'), (admin_id, 'INSERT')], 'default lane actor audit')

    invalid = b.post(f'/admin/gates/{gate_id}/lanes',
                     data={'lane_name': 'service', 'direction': 'SIDE'}, follow_redirects=True)
    check('Choose IN or OUT' in invalid.text, 'direction validation')
    added = b.post(f'/admin/gates/{gate_id}/lanes',
                   data={'lane_name': 'Service lane', 'direction': 'IN'}, follow_redirects=True)
    check('Lane added' in added.text, 'additional lane')
    extra_id = q1(c, "SELECT lane_id FROM gate_lanes WHERE gate_id = %s AND lane_name = 'Service lane'",
                  (gate_id,))
    renamed = b.post(f'/admin/gates/{gate_id}/lanes/{extra_id}/rename',
                     data={'lane_name': 'Service A'}, follow_redirects=True)
    check('renamed' in renamed.text, 'lane rename')
    eq(q1(c, "SELECT lane_name FROM gate_lanes WHERE lane_id = %s", (extra_id,)), 'Service A', 'renamed value')

    vehicle = registered(c)
    result, _reason, _session = entry(c, in_lane, vehicle.plate, card=vehicle.card)
    eq(result, 'ACCEPTED', 'entry via created IN lane')
    session_id = q1(c, "SELECT session_id FROM parking_sessions WHERE vehicle_id = %s", (vehicle.vehicle,))
    event_id = q1(c, "SELECT MAX(event_id) FROM gate_events WHERE vehicle_id = %s", (vehicle.vehicle,))
    before = q1(c, "SELECT entry_lane_id, entry_time FROM parking_sessions WHERE session_id = %s", (session_id,))

    for direction in ('OUT', 'IN'):
        changed = b.post(f'/admin/gates/{gate_id}/lanes/{in_lane}/direction',
                         data={'direction': direction}, follow_redirects=True)
        check(f'direction changed' in changed.text, f'direction changed to {direction}')
    eq(q1(c, "SELECT entry_lane_id, entry_time FROM parking_sessions WHERE session_id = %s", (session_id,)),
       before, 'historical session unchanged')
    eq(q1(c, "SELECT lane_direction FROM v_an_events WHERE event_id = %s", (event_id,)), 'IN',
       'event report uses direction snapshot')
    audit = q(c, "SELECT changed_by, JSON_UNQUOTE(JSON_EXTRACT(old_value, '$.direction')), "
                 "JSON_UNQUOTE(JSON_EXTRACT(new_value, '$.direction')), changed_at IS NOT NULL "
                 "FROM audit_logs WHERE table_name = 'gate_lanes' AND record_id = %s AND action = 'UPDATE' "
                 "ORDER BY audit_id", (in_lane,))
    eq(audit, [(admin_id, 'IN', 'OUT', 1), (admin_id, 'OUT', 'IN', 1)], 'direction audit snapshots')


@test('G2 OUT lane deactivation reports occupancy, requires confirmation, and protects last exit')
def _(c):
    username, _person_id = account(c, 'ADMIN')
    b = browser(username)
    baseline_out = q(c, "SELECT lane_id, status FROM gate_lanes WHERE direction = 'OUT'")
    existing_inside = q1(c, "SELECT COUNT(DISTINCT vehicle_id) FROM parking_sessions WHERE open_flag = 1")
    gate_ids = []
    try:
        ex(c, "UPDATE gate_lanes SET status = 'INACTIVE' WHERE direction = 'OUT'")
        for name in (uid('Exit A'), uid('Exit B')):
            r = b.post('/admin/gates', data={'gate_name': name}, follow_redirects=True)
            match = re.search(r'Gate (\d+) created with IN and OUT lanes', r.text)
            check(match is not None, 'test gate created')
            gate_ids.append(int(match.group(1)))
        gate_a, gate_b = gate_ids
        lane_a = q1(c, "SELECT lane_id FROM gate_lanes WHERE gate_id = %s AND direction = 'OUT'", (gate_a,))
        lane_b = q1(c, "SELECT lane_id FROM gate_lanes WHERE gate_id = %s AND direction = 'OUT'", (gate_b,))
        lane_a_in = q1(c, "SELECT lane_id FROM gate_lanes WHERE gate_id = %s AND direction = 'IN'", (gate_a,))
        vehicle = registered(c)
        result, _reason, _session = entry(c, lane_a_in, vehicle.plate, card=vehicle.card)
        eq(result, 'ACCEPTED', 'vehicle inside for OUT-lane checks')

        link_a, link_b = (f'/admin/gates/{g}/lanes/{n}/deactivate' for g, n in ((gate_a, lane_a), (gate_b, lane_b)))
        page = b.get('/admin/gates').text
        check(link_a in page and link_b in page, 'active lanes have a Deactivate link')

        confirm = b.get(f'/admin/gates/{gate_b}/lanes/{lane_b}/deactivate')
        check(f'{existing_inside + 1} vehicle(s) inside campus' in confirm.text
              and 'Another OUT lane is open' in confirm.text,
              'occupancy and alternate exit warning')
        b.post(f'/admin/gates/{gate_b}/lanes/{lane_b}/deactivate', data={}, follow_redirects=True)
        eq(q1(c, "SELECT status FROM gate_lanes WHERE lane_id = %s", (lane_b,)), 'ACTIVE',
           'confirmation required')
        done = b.post(f'/admin/gates/{gate_b}/lanes/{lane_b}/deactivate',
                      data={'confirmed': 'yes'}, follow_redirects=True)
        check(f'Lane {lane_b} deactivated' in done.text, 'confirmed deactivation allowed')
        blocked = b.get(f'/admin/gates/{gate_a}/lanes/{lane_a}/deactivate', follow_redirects=True)
        check('no other OUT lane is open' in blocked.text, 'last active OUT lane protected')
        eq(q1(c, "SELECT status FROM gate_lanes WHERE lane_id = %s", (lane_a,)), 'ACTIVE',
           'blocked lane remains active')
        page = b.get('/admin/gates').text
        check(link_a in page and link_b not in page, 'only the active lane keeps its Deactivate link')

        turned = b.post(f'/admin/gates/{gate_a}/lanes/{lane_a}/direction',
                        data={'direction': 'IN'}, follow_redirects=True)
        check('Cannot change this OUT lane to IN' in turned.text, 'last active OUT lane cannot become IN')
        eq(q1(c, "SELECT direction FROM gate_lanes WHERE lane_id = %s", (lane_a,)), 'OUT',
           'blocked lane keeps its direction')

        # An OUT lane of a closed gate is no way out (the exit procedure answers GATE_INACTIVE).
        ex(c, "UPDATE gate_lanes SET status = 'ACTIVE' WHERE lane_id = %s", (lane_b,))
        ex(c, "UPDATE gates SET status = 'INACTIVE' WHERE gate_id = %s", (gate_b,))
        b.post(f'/admin/gates/{gate_a}/lanes/{lane_a}/deactivate', data={'confirmed': 'yes'})
        b.post(f'/admin/gates/{gate_a}/lanes/{lane_a}/direction', data={'direction': 'IN'})
        eq(q(c, "SELECT direction, status FROM gate_lanes WHERE lane_id = %s", (lane_a,)), [('OUT', 'ACTIVE')],
           'an OUT lane of a closed gate does not count')

        # A second OUT lane of the same gate is a way out.
        b.post(f'/admin/gates/{gate_a}/lanes', data={'lane_name': 'OUT-2', 'direction': 'OUT'})
        done = b.post(f'/admin/gates/{gate_a}/lanes/{lane_a}/deactivate',
                      data={'confirmed': 'yes'}, follow_redirects=True)
        check(f'Lane {lane_a} deactivated' in done.text, 'another OUT lane of the same gate counts')
    finally:
        for gate_id in gate_ids:
            ex(c, "UPDATE gate_lanes SET status = 'INACTIVE' WHERE gate_id = %s", (gate_id,))
        for lane_id, status in baseline_out:
            ex(c, "UPDATE gate_lanes SET status = %s WHERE lane_id = %s", (status, lane_id))


@test('O1 owner gets a code as a QR image, shown once; the token in it opens the gate; a cancelled code does not')
def _(c):
    adm, plate = admin(c), new_plate()
    username, pid = account(c, 'OWNER')
    vid = call(c, 'sp_register_vehicle', adm, pid, CAR, *web.crypto.plate_columns(web.KEYS, plate), None)[6]
    call(c, 'sp_issue_permit', adm, vid, None, None, None)
    owner, guard = browser(username), browser(account(c, 'GUARD')[0])

    def create(kind):
        r = owner.post('/owner/codes', data={'vehicle_id': vid, 'code_type': kind}, follow_redirects=True)
        token = re.search(r'<code[^>]*>([^<]+)</code>', r.text)
        check(token and 'src="data:image/svg+xml' in r.text and f'{kind} code for' in r.text, f'{kind} page')
        again = owner.get('/owner/codes').text
        check(token.group(1) not in again and 'data:image' not in again, 'shown only once')
        return token.group(1)

    r = owner.post('/owner/codes', data={'vehicle_id': vid, 'code_type': 'EXIT'}, follow_redirects=True)
    check('Could not create code' in r.text and 'data:image' not in r.text, 'EXIT code while off campus')
    check('ENTER ALLOWED' in scan(guard, MAIN_IN, plate, code=create('ENTRY')), 'entry')
    check('EXIT ALLOWED' in scan(guard, SIDE_OUT, plate, code=create('EXIT')), 'exit')
    token = create('ENTRY')
    c.rollback()
    code_id = q1(c, "SELECT MAX(code_id) FROM access_codes WHERE vehicle_id = %s", (vid,))
    check('Code cancelled' in owner.post(f'/owner/codes/{code_id}/cancel', follow_redirects=True).text, 'cancel')
    check('CODE_REVOKED' in scan(guard, MAIN_IN, plate, code=token), 'cancelled code')


@test('W4 login: unknown user, wrong or overlong password and SQL text all give the same answer')
def _(c):
    username, _pid = account(c, 'GUARD')
    pages = set()
    for name, pw in ((username, 'wrong'), ('nobody', 'wrong'), (username, 'x' * 100), ('nobody', 'x' * 100),
                     ("' OR '1'='1", 'x'), (username + "' -- ", WEB_PW)):
        r = web.app.test_client().post('/login', data={'username': name, 'password': pw})
        eq(r.status_code, 200, f'{name[:12]!r}')
        pages.add(r.text)
    eq(len(pages), 1, 'different answers')


@test('W5 cookie: HttpOnly, SameSite=Lax, forged or edited cookies are not a login; pages are not cached')
def _(c):
    b = web.app.test_client()
    username, _pid = account(c, 'GUARD')
    r = b.post('/login', data={'username': username, 'password': WEB_PW})
    cookie = r.headers['Set-Cookie']
    check('HttpOnly' in cookie and 'SameSite=Lax' in cookie, cookie.split(';', 1)[1])
    eq(b.get('/guard').headers['Cache-Control'], 'no-store', 'Cache-Control')
    value = cookie.split('=', 1)[1].split(';')[0]
    forged = web.app.test_client()
    forged.set_cookie('session', ('A' if value[0] != 'A' else 'B') + value[1:])
    eq(forged.get('/guard').status_code, 302, 'edited cookie')


@test('W6 an account disabled, or a person deactivated, while logged in loses access at once')
def _(c):
    for sql, by_person in (("UPDATE app_users SET is_active = FALSE WHERE username = %s", False),
                           ("UPDATE persons SET status = 'INACTIVE' WHERE person_id = %s", True)):
        username, pid = account(c, 'ADMIN')
        b = browser(username)
        eq(b.get('/admin/persons').status_code, 200, 'before')
        ex(c, sql, (pid if by_person else username,))
        eq(b.get('/admin/persons').status_code, 302, 'after')


@test('W7 names typed by users are shown as text, never as HTML (admin and guard pages)')
def _(c):
    evil = '<script>alert(1)</script>'
    guard_name, _pid = account(c, 'GUARD')
    b = browser(guard_name)
    b.post('/guard/guest', data={'plate': new_plate(), 'visitor_name': 'Evil Name', 'vehicle_type_id': CAR,
                                 'person_type_id': DELIVERY, 'valid_until': in_days(1)})
    # the form refuses such a name (G4b): written directly, so that the page's own escaping is tested
    ex(c, "UPDATE guest_passes SET visitor_name = %s WHERE visitor_name = 'Evil Name'", (evil,))
    account(c, 'OWNER', name=evil)
    for page in (b.get('/guard').text, browser(account(c, 'ADMIN')[0]).get('/admin/persons').text):
        check(evil not in page, 'raw HTML in the page')
        check('&lt;script&gt;alert(1)' in page, 'escaped name not on the page')


@test('W8 the debugger is off, and database errors are not shown')
def _(c):
    check(not web.app.debug, 'debug mode')
    b = browser(account(c, 'GUARD')[0])
    r = b.post('/guard/guest', follow_redirects=True,
               data={'plate': new_plate(), 'visitor_name': 'Test', 'vehicle_type_id': 99,
                     'person_type_id': DELIVERY, 'valid_until': in_days(1)})
    check('Could not issue guest pass' in r.text, 'message')
    for word in ('fk_', 'FOREIGN KEY', 'campusflow', 'CONSTRAINT'):
        check(word not in r.text, f'{word} on the page')


# ---------------------------------------------------------------- guard pages

@test('G1 scan in at the main gate and out at the side gate; the plate is shown masked only')
def _(c):
    plate, card = owned_vehicle(c)
    b = browser(account(c, 'GUARD')[0])
    check('ENTER ALLOWED' in scan(b, MAIN_IN, plate, card=card), 'entry')
    page = b.get('/guard').text
    check(web.crypto.mask_plate(plate) in page and plate not in page, 'masked plate only')
    check('EXIT ALLOWED' in scan(b, SIDE_OUT, plate, card=card), 'exit at the other gate')


@test('G2 sending the same form twice (double click, reload) logs one event and shows the same answer')
def _(c):
    plate, card = owned_vehicle(c)
    b, rid = browser(account(c, 'GUARD')[0]), secrets.token_hex(16)
    first, second = (scan(b, MAIN_IN, plate, rid=rid, card=card) for _i in range(2))
    check('ENTER ALLOWED' in first, first)
    eq(second, first, 'answer')
    eq(q1(c, "SELECT COUNT(*) FROM gate_events WHERE request_id = %s", (rid,)), 1, 'events')
    ids = {re.search(r'name="request_id" value="([0-9a-f]{32})"', b.get('/guard').text).group(1) for _i in range(2)}
    eq(len(ids), 2, 'a new page has a new request id')


@test('G3 refused scan: reason shown; override needs a reason, then is logged with the guard and an alert')
def _(c):
    plate, _card = owned_vehicle(c)
    username, _pid = account(c, 'GUARD')
    b = browser(username)
    check('NO_CREDENTIAL' in scan(b, MAIN_IN, plate), 'no card')
    check('reason is required' in scan(b, MAIN_IN, plate, action='override', reason='  '), 'reason required')
    rid = secrets.token_hex(16)
    check('ENTER ALLOWED' in scan(b, MAIN_IN, plate, rid=rid, action='override', reason='forgot the card'), 'override')
    row = q(c, "SELECT u.username, e.override_reason, a.alert_type FROM gate_events e "
               "JOIN app_users u ON u.user_id = e.guard_user_id JOIN alerts a ON a.event_id = e.event_id "
               "WHERE e.request_id = %s", (rid,))
    eq(row, [(username, 'forgot the card', 'MANUAL_OVERRIDE')], 'log')
    alert = q1(c, "SELECT a.alert_id FROM alerts a JOIN gate_events e ON e.event_id = a.event_id "
                  "WHERE e.request_id = %s", (rid,))
    b.post(f'/guard/alerts/{alert}/resolve')
    eq(q1(c, "SELECT u.username FROM alerts a JOIN app_users u ON u.user_id = a.resolved_by "
             "WHERE a.alert_id = %s", (alert,)), username, 'resolved by')


@test('G3b parking table: every vehicle inside is reachable by page, and an action returns to the same page')
def _(c):
    b = browser(account(c, 'GUARD')[0])
    first = None
    for _i in range(web.PAGE_SIZE + 1):
        r = registered(c)
        sid = entry(c, MAIN_IN, r.plate, card=r.card)[2]
        first = first or sid
    field = f'name="session_id" value="{first}"'
    check(field not in b.get('/guard').text, 'oldest vehicle is not on page 1')
    pages = int(re.search(r'Page 1 of (\d+)', b.get('/guard').text).group(1))
    page = next((n for n in range(2, pages + 1) if field in b.get(f'/guard?page={n}').text), None)
    check(page, 'oldest vehicle found on a later page')
    r = b.post(f'/guard/parking-area?page={page}',
               data={'session_id': first, 'area_id': q1(c, "SELECT area_id FROM parking_areas WHERE area_type = 'MOTORCYCLE'")})
    check(f'page={page}' in r.location, r.location)
    eq(q1(c, "SELECT COUNT(*) FROM parking_area_assignments WHERE session_id = %s", (first,)), 1, 'area stored')


@test('G4 guest: refused without a pass, then pass issued on the page, in and out by plate')
def _(c):
    plate, b = new_plate(), browser(account(c, 'GUARD')[0])
    check('UNKNOWN_VEHICLE' in scan(b, MAIN_IN, plate), 'before the pass')
    r = b.post('/guard/guest', follow_redirects=True,
               data={'plate': plate, 'visitor_name': 'Shipper', 'phone': '0900000009', 'vehicle_type_id': MOTORCYCLE,
                     'person_type_id': DELIVERY, 'valid_until': in_days(1)})
    check('Guest pass issued for Shipper' in r.text, 'pass issued')
    check('ENTER ALLOWED' in scan(b, MAIN_IN, plate), 'entry')
    check('EXIT ALLOWED' in scan(b, MAIN_OUT, plate), 'exit')


@test('G4b guest form: bad names are refused and the form keeps what was typed; good names pass')
def _(c):
    b = browser(account(c, 'GUARD')[0])
    form = {'phone': '0900000009', 'vehicle_type_id': CAR, 'person_type_id': DELIVERY, 'valid_until': in_days(1)}
    for name in ('', '   ', '12345', 'Nguyen Van 4', '@@##', 'A', '<b>An</b>', '\U0001F600'):
        plate = new_plate()
        r = b.post('/guard/guest', data={**form, 'plate': plate, 'visitor_name': name})
        check('Could not issue guest pass' in r.text, repr(name))
        check(f'value="{plate}"' in r.text and 'value="0900000009"' in r.text, 'typed values kept')
        check(f'<option value="{DELIVERY}" selected>' in r.text, 'choice kept')
    for name in ('Nguy\u1ec5n Th\u1ecb \u00c1nh', 'Nguye\u0302\u0303n An', "Jean-Luc O'Neil", 'O\u2019Neil', 'Dr. An'):
        r = b.post('/guard/guest', data={**form, 'plate': new_plate(), 'visitor_name': name}, follow_redirects=True)
        check('Guest pass issued' in r.text, repr(name))
    r = b.post('/guard/guest', data={**form, 'plate': new_plate(), 'visitor_name': 'An', 'valid_until': in_days(8)})
    check('7 days at most' in r.text, 'too long')


@test('G4c cancel button: an unused pass is cancelled and the plate no longer enters')
def _(c):
    b, plate = browser(account(c, 'GUARD')[0]), new_plate()
    b.post('/guard/guest', data={'plate': plate, 'visitor_name': 'Mistyped', 'vehicle_type_id': CAR,
                                 'person_type_id': VISITOR, 'valid_until': in_days(1)})
    pid = q1(c, "SELECT MAX(guest_pass_id) FROM guest_passes WHERE visitor_name = 'Mistyped'")
    check(f'/guard/guest/{pid}/cancel' in b.get('/guard').text, 'button')
    check('Guest pass cancelled' in b.post(f'/guard/guest/{pid}/cancel', follow_redirects=True).text, 'message')
    check(f'/guard/guest/{pid}/cancel' not in b.get('/guard').text, 'gone')
    check('ENTRY DENIED' in scan(b, MAIN_IN, plate), 'entry')


@test('G5 wrong input gives a message, never an error page, and logs no event')
def _(c):
    b = browser(account(c, 'GUARD')[0])
    before = q1(c, "SELECT COUNT(*) FROM gate_events")
    for fields in ({'plate': 'abc'}, {'lane': 999}, {'lane': 'x'}, {'card': 'zz'}, {'rid': 'not-an-id'}):
        text = scan(b, **{'lane': MAIN_IN, 'plate': new_plate(), **fields})
        check('Could not send' in text, f'{fields}: {text[:80]}')
    c.rollback()
    eq(q1(c, "SELECT COUNT(*) FROM gate_events"), before, 'events')


@test('D1 admin and analyst dashboards render charts, handle bad filters, and export CSV')
def _(c):
    adm = browser(account(c, 'ADMIN')[0])
    r_adm = adm.get('/admin')
    eq(r_adm.status_code, 200, 'admin dashboard')
    for token in ('Operations Overview', 'adminCampusChart', 'adminDailyChart', 'adminAlertsChart', 'dashboard.css', 'charts.js'):
        check(token in r_adm.text, f'missing {token} on /admin')

    an = browser(account(c, 'ANALYST')[0])
    for qs in ({}, {'range': '30'}, {'range': '999', 'gate': "'; DROP TABLE x; --"}):
        r_an = an.get('/analyst', query_string=qs)
        eq(r_an.status_code, 200, f'/analyst {qs}')
        for token in ('Traffic Analytics', 'anDailyChart', 'anHoursChart', 'anCampusChart', 'anDwellChart', 'anRejectsChart'):
            check(token in r_an.text, f'missing {token} on /analyst {qs}')
    check('last 14 days' in an.get('/analyst', query_string={'range': '999'}).text, 'invalid range falls back to 14d')

    r_csv = an.get('/analyst/export.csv', query_string={'range': '7'})
    eq(r_csv.status_code, 200, 'csv status')
    check(r_csv.headers['Content-Type'].startswith('text/csv'), 'csv content-type')
    check('campusflow_traffic_7d.csv' in r_csv.headers['Content-Disposition'], 'csv filename')
    lines = r_csv.text.strip().splitlines()
    eq(lines[0], 'date,gate,entries,exits,avg_7d_total', 'csv header')
    eq(len(lines), 8, 'csv header + 7 days')


@test('D2 7-day average counts the days before the window; months, years and deliveries match the tables')
def _(c):
    ex(c, 'SET TIMESTAMP = DEFAULT')                       # real clock, like the web app
    today = q1(c, 'SELECT CURDATE()')
    old = connect(f'{today - timedelta(days=8)} 10:00:00')               # outside a 7-day window, inside its first average
    r = registered(old)
    check('ACCEPTED' in entry(old, MAIN_IN, r.plate, card=r.card), 'entry 8 days ago')
    data = web.analytics.get_analyst_dashboard(c, 7)
    eq(len(data['daily_table']), 7, 'days shown')
    for row in data['daily_table']:
        n = sum(q1(c, f"SELECT COUNT(*) FROM parking_sessions WHERE {col} >= %s - INTERVAL 6 DAY "
                      f"AND {col} < %s + INTERVAL 1 DAY", (row['day'], row['day']))
                for col in ('entry_time', 'exit_time'))
        eq(row['avg_7d'], round(n / 7, 1), f"average of {row['day']}")
    check(data['daily_table'][-1]['avg_7d'] > 0, 'the entry before the window is in the first average')

    entries, exits = q1(c, 'SELECT COUNT(*) FROM parking_sessions'), q1(c, 'SELECT COUNT(exit_time) FROM parking_sessions')
    deliveries = q1(c, "SELECT COUNT(*) FROM v_an_sessions WHERE person_type = 'DELIVERY'")
    for table in ('monthly', 'yearly'):
        eq((sum(r['entries'] for r in data[table]), sum(r['exits'] for r in data[table])), (entries, exits), table)
    eq(sum(r['deliveries'] for r in data['monthly']), deliveries, 'deliveries')
    by_gate = [web.analytics.get_analyst_dashboard(c, 7, g)['monthly'] for g in data['gates']]
    eq(sum(r['entries'] + r['exits'] for m in by_gate for r in m), entries + exits, 'gates add up to the total')
    page = browser(account(c, 'ANALYST')[0]).get('/analyst').text
    for token in ('anMonthlyChart', 'anDeliveriesChart', 'Yearly traffic'):
        check(token in page, f'missing {token} on /analyst')


def main():
    global web
    root = connect()
    if q(root, "SELECT 1 FROM mysql.user WHERE User IN (%s)" % ','.join(['%s'] * len(ACCOUNTS)), tuple(ACCOUNTS)) \
            and os.environ.get('CF_TEST_ACCOUNTS') != 'recreate':
        raise SystemExit('cf_* accounts already exist on this server; this test would replace them. '
                         'Set CF_TEST_ACCOUNTS=recreate to allow it.')
    create_accounts(root, PW, config.account_host(), replace=True)   # checked just above
    root.close()
    try:
        import web as web_module
        web = web_module
        web.app.logger.disabled = True         # expected errors are checked, not printed
        suite.run([INVARIANT_CHECK])
    finally:
        root = connect()
        drop_accounts(root, config.account_host())
        root.close()


if __name__ == '__main__':
    main()
