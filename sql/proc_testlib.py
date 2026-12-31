"""Shared helpers for the procedure-level tests (test_procedures.py, test_concurrency_procs.py).

Every test builds its own people / vehicles with unique labels, so tests can share one
database. Dummy HMACs are SHA-256 of a label (no real plate, card UID or code).
The clock is moved per connection with SET TIMESTAMP, so NOW(3) in the procedures is
deterministic; times are campus local time.
"""
import hashlib
import itertools
import os
import mysql.connector
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: host / socket / credentials from env or .env)

MAIN_IN, MAIN_OUT, SIDE_IN, SIDE_OUT = 1, 2, 3, 4          # lanes from seed_minimal.sql
STUDENT, TRAINEE, FACULTY_STAFF, VISITOR, DELIVERY = 1, 2, 3, 4, 5
MOTORCYCLE, CAR = 1, 2
DAY = '2026-12-21 10:00:00'                                 # default clock: no policy applies

_seq = itertools.count(1)
_run = os.urandom(3).hex()                                # labels unique across runs


def uid(prefix):
    return f'{prefix}-{_run}-{next(_seq)}'


def H(label):
    """Dummy 32-byte HMAC for a label."""
    return hashlib.sha256(label.encode()).digest()


def connect(now=DAY):
    c = config.connect()                     # setup account (root by default), see app/config.py
    set_now(c, now)
    return c


def set_now(c, now):
    cur = c.cursor()
    cur.execute("SET TIMESTAMP = UNIX_TIMESTAMP(%s)", (now,))
    cur.close()


def q(c, sql, args=()):
    """Run a query in a fresh snapshot and return all rows."""
    c.commit()
    cur = c.cursor()
    cur.execute(sql, args)
    rows = cur.fetchall() if cur.with_rows else []
    cur.close()
    c.commit()
    return rows


def q1(c, sql, args=()):
    rows = q(c, sql, args)
    return rows[0][0] if rows else None


def ex(c, sql, args=()):
    cur = c.cursor()
    cur.execute(sql, args)
    last = cur.lastrowid
    cur.close()
    c.commit()
    return last


# Position of the caller's user id in each procedure that checks it against @app_user_id.
# call() plays the backend: it sets @app_user_id to that argument before the call.
ACTOR_ARG = {
    'sp_create_access_code': 0, 'sp_revoke_access_code': 0, 'sp_issue_guest_pass': 0,
    'sp_cancel_guest_pass': 0,
    'sp_issue_permit': 0, 'sp_set_permit_status': 0, 'sp_register_vehicle': 0,
    'sp_assign_owner': 0, 'sp_transfer_vehicle': 0, 'sp_lift_blacklist': 0,
    'sp_resolve_alert': 0, 'sp_guard_override_entry': 3, 'sp_guard_override_exit': 3,
    'sp_register_long_stay': 0, 'sp_set_vehicle_policy': 0, 'sp_set_parking_area': 0,
    'sp_record_improper_parking': 0, 'sp_notify_parking_violation': 0,
    'sp_owner_vehicles': 0, 'sp_owner_history': 0, 'sp_owner_codes': 0,
}


def set_actor(c, user_id):
    cur = c.cursor()
    cur.execute("SET @app_user_id = %s", (user_id,))
    cur.close()


def call(c, proc, *args):
    """Call a procedure; return its OUT values (the trailing None placeholders)."""
    if proc in ACTOR_ARG:
        set_actor(c, args[ACTOR_ARG[proc]])
    try:
        cur = c.cursor()
        res = cur.callproc(proc, args)
        cur.close()
        c.commit()
    finally:
        if proc in ACTOR_ARG:
            c.rollback()                 # the procedure commits itself; this only ends a failed call
            set_actor(c, None)           # like the backend: the actor lives for one request only
    return res


class Refused(Exception):
    pass


def call_refused(c, proc, *args):
    """Call a procedure expected to SIGNAL; return the error message (or raise if it succeeded)."""
    try:
        call(c, proc, *args)
    except mysql.connector.Error as e:
        c.rollback()
        return e.msg
    raise Refused(f'{proc} succeeded but should have been refused')


# ---------------- fixtures ----------------

def person(c, ptype=STUDENT, status='ACTIVE'):
    name = uid('p')
    return ex(c, "INSERT INTO persons (person_type_id, full_name, email, status) VALUES (%s,%s,%s,%s)",
              (ptype, name, name + '@test.local', status))


def user(c, person_id, role):
    return ex(c, "INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,'x',%s)",
              (person_id, uid('u'), role))


def guard(c):
    return user(c, person(c, FACULTY_STAFF), 'GUARD')


def admin(c):
    return user(c, person(c, FACULTY_STAFF), 'ADMIN')


class Reg:
    """A registered vehicle: owner person, OWNER account, vehicle, plate, card, permit."""


def registered(c, ptype=STUDENT, vtype=MOTORCYCLE, permit_from='2026-09-01', permit_until=None,
               with_permit=True):
    r = Reg()
    r.person = person(c, ptype)
    r.user = user(c, r.person, 'OWNER')
    r.plate_label = uid('plate')
    r.plate = H(r.plate_label)
    r.vehicle = ex(c, "INSERT INTO vehicles (vehicle_type_id, owner_person_id, plate_hmac, plate_enc, plate_masked) "
                      "VALUES (%s,%s,%s,0x00,'00X-***00')", (vtype, r.person, r.plate))
    r.card_label = uid('card')
    r.card = H(r.card_label)
    r.card_id = ex(c, "INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s,%s)", (r.person, r.card))
    r.permit = None
    if with_permit:
        r.permit = ex(c, "INSERT INTO permits (vehicle_id, valid_from, valid_until) VALUES (%s,%s,%s)",
                      (r.vehicle, permit_from, permit_until))
    return r


def guest_pass(c, guard_id, plate, ptype=VISITOR, valid_until='2026-12-21 18:00:00', vtype=CAR):
    """Issue a guest pass through the procedure; returns (pass_id, vehicle_id)."""
    res = call(c, 'sp_issue_guest_pass', guard_id, plate, b'\x00', '00G-***00', vtype, ptype,
               uid('visitor'), None, valid_until, None, None)
    return res[9], res[10]


def new_code(c, r, code_type):
    """Owner creates a code; returns (code_id, token_hmac)."""
    tok = H(uid('code'))
    res = call(c, 'sp_create_access_code', r.user, r.vehicle, code_type, tok, None, None)
    return res[4], tok


# ---------------- gate calls ----------------

def entry(c, lane, plate, card=None, code=None, rid=None):
    rid = rid or uid('req')
    res = call(c, 'sp_entry', rid, lane, plate, card, code, None, None, None)
    return res[5], res[6], res[7]


def exit_(c, lane, plate, card=None, code=None, rid=None):
    rid = rid or uid('req')
    res = call(c, 'sp_exit', rid, lane, plate, card, code, None, None, None)
    return res[5], res[6], res[7]


def override_entry(c, lane, plate, guard_id, reason='guard check', rid=None):
    rid = rid or uid('req')
    res = call(c, 'sp_guard_override_entry', rid, lane, plate, guard_id, reason, None, None, None)
    return res[5], res[6], res[7]


def override_exit(c, lane, plate, guard_id, reason='guard check', rid=None):
    rid = rid or uid('req')
    res = call(c, 'sp_guard_override_exit', rid, lane, plate, guard_id, reason, None, None, None)
    return res[5], res[6], res[7]


# ---------------- invariants ----------------

INVARIANTS = {
    'dwell limit stored on a session equals the one of its policy (used policies are frozen)':
        "SELECT COUNT(*) FROM parking_sessions s JOIN access_policies p ON p.policy_id = s.policy_id "
        "WHERE NOT (s.applied_max_dwell_minutes <=> p.max_dwell_minutes)",
    'at most one open session per vehicle':
        "SELECT COUNT(*) FROM (SELECT vehicle_id FROM parking_sessions WHERE exit_time IS NULL "
        "GROUP BY vehicle_id HAVING COUNT(*) > 1) x",
    'at most one valid code per vehicle':
        "SELECT COUNT(*) FROM (SELECT vehicle_id FROM access_codes WHERE valid_flag = 1 "
        "GROUP BY vehicle_id HAVING COUNT(*) > 1) x",
    'never used and revoked together':
        "SELECT COUNT(*) FROM access_codes WHERE used_at IS NOT NULL AND revoked_at IS NOT NULL",
    'every session has its accepted IN event (same lane and credential)':
        "SELECT COUNT(*) FROM parking_sessions s WHERE NOT EXISTS (SELECT 1 FROM gate_events e "
        " WHERE e.accepted_session_id = s.session_id AND e.direction = 'IN' "
        " AND e.lane_id = s.entry_lane_id AND e.card_id <=> s.entry_card_id "
        " AND e.code_id <=> s.entry_code_id)",
    'every closed session has its accepted OUT event (same lane)':
        "SELECT COUNT(*) FROM parking_sessions s WHERE s.exit_time IS NOT NULL AND NOT EXISTS ("
        " SELECT 1 FROM gate_events e WHERE e.accepted_session_id = s.session_id "
        " AND e.direction = 'OUT' AND e.lane_id = s.exit_lane_id AND e.code_id <=> s.exit_code_id)",
    'no open session on a RETIRED vehicle':
        "SELECT COUNT(*) FROM parking_sessions s JOIN vehicles v ON v.vehicle_id = s.vehicle_id "
        "WHERE s.exit_time IS NULL AND v.status = 'RETIRED'",
    'used codes belong to a session':
        "SELECT COUNT(*) FROM access_codes a WHERE a.used_at IS NOT NULL AND NOT EXISTS ("
        " SELECT 1 FROM parking_sessions s WHERE s.entry_code_id = a.code_id OR s.exit_code_id = a.code_id)",
}


def broken_invariants(c):
    return [name for name, sql in INVARIANTS.items() if q1(c, sql) != 0]
