"""Owner read paths (views.sql: sp_owner_vehicles / sp_owner_history / sp_owner_codes):
an owner sees only their own vehicles, sessions and codes (FR9, FR11).

Run on a fresh database (schema, seed, procedures, triggers, views):
  python3 test_owner_isolation.py
"""
import warnings
from sec_testlib import *

warnings.filterwarnings("ignore", category=DeprecationWarning)   # cursor.stored_results()

suite = Suite()
test = suite.test


def owner_rows(c, proc, owner_user, *args):
    """Call an owner procedure as the backend would; rows as dicts."""
    set_actor(c, owner_user)
    cur = c.cursor()
    try:
        cur.callproc(proc, (owner_user,) + args)
        out = []
        for res in cur.stored_results():
            cols = [d[0] for d in res.description]
            out += [dict(zip(cols, row)) for row in res.fetchall()]
        return out
    finally:
        cur.close()
        c.rollback()
        set_actor(c, None)


def visit(c, r):
    """Card entry + exit; returns the session id."""
    res, why, sid = entry(c, MAIN_IN, r.plate, card=r.card)
    eq((res, why), ('ACCEPTED', None), 'entry')
    res, why, _ = exit_(c, MAIN_OUT, r.plate, card=r.card)
    eq((res, why), ('ACCEPTED', None), 'exit')
    return sid


def second_vehicle(c, owner):
    """Another registered vehicle for the same owner (same person, same OWNER account)."""
    plate = H(uid('plate'))
    vid = ex(c, "INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) "
                "VALUES (%s,%s,%s,0x00,'00X-***00')", (CAR, owner.person, plate))
    ex(c, "INSERT INTO permits (vehicle_id, valid_from) VALUES (%s, '2026-09-01')", (vid,))
    return vid


@test('O1 each owner lists only their own ACTIVE vehicles')
def _(c):
    a, b = registered(c), registered(c)
    extra = second_vehicle(c, a)
    eq(sorted(r['vehicle_id'] for r in owner_rows(c, 'sp_owner_vehicles', a.user)),
       sorted([a.vehicle, extra]), 'A vehicles')
    eq([r['vehicle_id'] for r in owner_rows(c, 'sp_owner_vehicles', b.user)], [b.vehicle], 'B vehicles')
    check(all('plate_hmac' not in r and 'plate_enc' not in r for r in owner_rows(c, 'sp_owner_vehicles', a.user)),
          'no plate secrets in output')


@test('O2 history shows only the caller\'s sessions')
def _(c):
    a, b = registered(c), registered(c)
    sa, sb = visit(c, a), visit(c, b)
    ha = [r['session_id'] for r in owner_rows(c, 'sp_owner_history', a.user, None, None)]
    hb = [r['session_id'] for r in owner_rows(c, 'sp_owner_history', b.user, None, None)]
    eq((ha, hb), ([sa], [sb]), 'histories')


@test('O3 guest-pass visits from before the vehicle was registered never appear (FR11)')
def _(c):
    adm, g = admin(c), guard(c)
    plate = H(uid('plate'))
    _p, vid = guest_pass(c, g, plate)
    res, why, guest_sid = entry(c, MAIN_IN, plate)
    eq((res, why), ('ACCEPTED', None), 'guest entry')
    exit_(c, MAIN_OUT, plate)
    owner = person(c)
    own_user = user(c, owner, 'OWNER')
    call(c, 'sp_assign_owner', adm, vid, owner)
    call(c, 'sp_issue_permit', adm, vid, '2026-12-01', None, None)
    card = H(uid('card'))
    ex(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s, %s)", (owner, card))
    res, why, own_sid = entry(c, MAIN_IN, plate, card=card)
    eq((res, why), ('ACCEPTED', None), 'owner entry')
    eq([r['session_id'] for r in owner_rows(c, 'sp_owner_history', own_user, None, None)], [own_sid],
       'only the permit session')
    check(guest_sid != own_sid, 'two different sessions')


@test('O4 after a sale: seller keeps their history, buyer does not see it')
def _(c):
    adm = admin(c)
    a = registered(c)
    sid = visit(c, a)
    buyer = person(c)
    buyer_user = user(c, buyer, 'OWNER')
    new_vid = call(c, 'sp_transfer_vehicle', adm, a.vehicle, buyer, None)[3]
    eq([r['session_id'] for r in owner_rows(c, 'sp_owner_history', a.user, None, None)], [sid], 'seller history')
    eq(owner_rows(c, 'sp_owner_history', buyer_user, None, None), [], 'buyer history')
    eq(owner_rows(c, 'sp_owner_vehicles', a.user), [], 'seller has no ACTIVE vehicle')
    eq([r['vehicle_id'] for r in owner_rows(c, 'sp_owner_vehicles', buyer_user)], [new_vid], 'buyer vehicle')


@test('O5 codes: own codes only, never the code HMAC')
def _(c):
    a, b = registered(c), registered(c)
    code_a, _t = new_code(c, a, 'ENTRY')
    new_code(c, b, 'ENTRY')
    rows = owner_rows(c, 'sp_owner_codes', a.user)
    eq([(r['code_id'], r['state']) for r in rows], [(code_a, 'VALID')], 'A codes')
    check(all('code_hmac' not in r for r in rows), 'no code HMAC in output')


@test('O6 history time window is [from, to)')
def _(c):
    a = registered(c)
    sid = visit(c, a)                                  # entry at DAY = 2026-12-21 10:00
    w = lambda f, t: [r['session_id'] for r in owner_rows(c, 'sp_owner_history', a.user, f, t)]
    eq(w('2026-12-21 10:00:00', '2026-12-21 10:00:01'), [sid], 'inside')
    eq(w('2026-12-21 10:00:01', None), [], 'after')
    eq(w(None, '2026-12-21 10:00:00'), [], 'before (end exclusive)')


@test('O7 refused: another owner\'s id, a guard account, no @app_user_id')
def _(c):
    a, b = registered(c), registered(c)
    g = guard(c)
    for proc, extra in (('sp_owner_vehicles', ()), ('sp_owner_history', (None, None)), ('sp_owner_codes', ())):
        set_actor(c, b.user)                           # logged in as B, asks for A's data
        try:
            cur = c.cursor(); cur.callproc(proc, (a.user,) + extra); cur.close()
            raise Fail(f'{proc} answered for another owner')
        except mysql.connector.Error as e:
            check('does not match @app_user_id' in e.msg, f'{proc}: {e.msg}')
        finally:
            c.rollback(); set_actor(c, None)
        try:
            owner_rows(c, proc, g, *extra)
            raise Fail(f'{proc} answered a guard')
        except mysql.connector.Error as e:
            check('not an active OWNER' in e.msg, f'{proc}: {e.msg}')


if __name__ == '__main__':
    suite.run([INVARIANT_CHECK])
