"""CampusFlow gate simulator: many gates scanning at once, through the same stored procedures
a real gate would call (README: hardware is simulated, not integrated).

    python3 sim/gate_simulator.py --vehicles 200 --guests 40 --requests 5000 --threads 8

1. Seed (root, through the admin procedures with a simulator ADMIN account as actor):
   people, cards, vehicles (sp_register_vehicle), permits (sp_issue_permit), and a GUARD
   account. Plates and card UIDs are synthetic; their HMACs / ciphertexts come from
   app/crypto.py, exactly like the web app would compute them.
2. Run: worker threads, each with its own pooled connection, send entry / exit requests at
   random lanes. As a gate device the worker has no user (@app_user_id NULL); guest passes
   are issued by the simulator guard with its user id (app/db.request_connection).
   The gate account is cf_guard when CF_DB_PASSWORD_GUARD is set, otherwise the setup account.
   Connection settings: app/config.py (env or .env; socket auto-detected on Linux / macOS).
   Mixed in on purpose: unknown plates, unknown cards, wrong-direction lanes, identical retries
   (must replay the first result, reject reason and session id), a request id reused for another request (must be
   REQUEST_CONFLICT), and the races that random picks create (two gates, one vehicle).
3. Check: throughput, latency, result / reject-reason counts; then the state invariants in
   proc_testlib.INVARIANTS (no access codes are used here, so the code ones hold trivially) and "one gate_events row per request id". Exit code 1 if any fails.

Keys: CF_* keys from the environment / .env (app/crypto.load_keys); --ephemeral-keys makes
throwaway keys (fine for tests and benchmarks, the seeded plates cannot be looked up later).
Times are real (NOW), so the seed policy "side gate closed 22:00-06:00" applies at night
and far more requests are rejected then: compare runs made at the same time of day.
"""
import argparse
import base64
import collections
import os
import random
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), os.path.join(ROOT, 'sql')]
import mysql.connector  # noqa: E402
import config  # noqa: E402
import crypto  # noqa: E402
import db  # noqa: E402
from config import load_dotenv  # noqa: E402
from proc_testlib import INVARIANTS  # noqa: E402

PROVINCES = ['29', '30', '31', '51', '43', '15', '36', '37']
LETTERS = 'ABCDEFGHKLMNPSTUVXYZ'


def conn_kw():
    return config.connection_kwargs()


def root_pool():
    user, pw = config.setup_credentials()
    return db.make_pool(user, pw, size=1, **conn_kw())


def random_plate(rng, taken):
    while True:
        p = f'{rng.choice(PROVINCES)}{rng.choice(LETTERS)}-{rng.randrange(10000, 99999)}'
        if p not in taken:
            taken.add(p)
            return p


def random_uid(rng):
    return ':'.join(f'{rng.randrange(256):02X}' for _ in range(7))


# ---------------------------------------------------------------- seed

class World:
    def __init__(self):
        self.lanes_in, self.lanes_out = [], []
        self.registered = []      # dicts: plate, plate_hmac, card_hmac
        self.guests = []          # dicts: plate, plate_hmac
        self.guard_user = None
        self.state = {}           # plate -> 'OUT' / 'IN' (what the simulator believes)
        self.lock = threading.Lock()


def seed(args, keys, rng):
    w = World()
    root = root_pool()
    tag = f'sim{os.getpid()}{int(time.time())}'
    with db.request_connection(root, None) as c:
        cur = c.cursor()
        # simulator accounts, created as root (audited as the system actor)
        cur.execute("SELECT person_type_id FROM person_types WHERE name = 'FACULTY_STAFF'")
        staff = cur.fetchone()[0]
        ids = []
        for role in ('ADMIN', 'GUARD'):
            cur.execute("INSERT INTO persons (person_type_id, full_name, email) VALUES (%s, %s, %s)",
                        (staff, f'Simulator {role.lower()}', f'{tag}.{role.lower()}@sim.local'))
            cur.execute("INSERT INTO app_users (person_id, username, password_hash, role) VALUES (%s,%s,'!',%s)",
                        (cur.lastrowid, f'{tag}.{role.lower()}', role))
            ids.append(cur.lastrowid)
        c.commit()
        adm, w.guard_user = ids
        cur.execute("SELECT person_type_id FROM person_types WHERE name NOT IN ('VISITOR','DELIVERY')")
        ptypes = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT vehicle_type_id FROM vehicle_types")
        vtypes = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT lane_id, direction FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id "
                    "WHERE l.status = 'ACTIVE' AND g.status = 'ACTIVE'")
        for lane, d in cur.fetchall():
            (w.lanes_in if d == 'IN' else w.lanes_out).append(lane)

    taken = set()
    with db.request_connection(root, adm) as c:       # acting as the simulator admin
        cur = c.cursor()
        for i in range(args.vehicles):
            plate, uid = random_plate(rng, taken), random_uid(rng)
            cur.execute("INSERT INTO persons (person_type_id, full_name, email, phone_enc) VALUES (%s,%s,%s,%s)",
                        (rng.choice(ptypes), f'Sim owner {i}', f'{tag}.{i}@sim.local',
                         crypto.phone_enc(keys, f'09{rng.randrange(10**7, 10**8)}')))
            person = cur.lastrowid
            card = crypto.card_hmac(keys, uid)
            cur.execute("INSERT INTO cards (person_id, card_uid_hmac) VALUES (%s, %s)", (person, card))
            c.commit()
            ph, enc, masked = crypto.plate_columns(keys, plate)
            out, _ = db.call_proc(c, 'sp_register_vehicle', (adm, person, rng.choice(vtypes), ph, enc, masked, None))
            db.call_proc(c, 'sp_issue_permit', (adm, out[6], None, None, None))
            c.commit()
            w.registered.append(dict(plate=plate, plate_hmac=ph, card_hmac=card))
            w.state[plate] = 'OUT'
        for _i in range(args.guests):
            plate = random_plate(rng, taken)
            w.guests.append(dict(plate=plate, plate_hmac=crypto.plate_hmac(keys, plate), pass_ok=False))
            w.state[plate] = 'OUT'
    return w


# ---------------------------------------------------------------- run

class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.results = collections.Counter()
        self.latency = []
        self.request_ids = set()
        self.errors = collections.Counter()
        self.refused_passes = 0       # guest already on campus: expected, reported only

    def add(self, rid, outcome, seconds):
        with self.lock:
            self.results[outcome] += 1
            self.latency.append(seconds)
            self.request_ids.add(rid)


def worker(n, args, keys, w, pool, stats, rng, deadline_count):
    def gate(proc, lane, plate_hmac, card=None, rid=None):
        rid = rid or f'sim-{os.getpid()}-{n}-{rng.getrandbits(64):016x}'
        t = time.perf_counter()
        with db.request_connection(pool, None) as c:
            out, _ = db.call_proc(c, proc, (rid, lane, plate_hmac, card, None, None, None, None))
            c.commit()
        stats.add(rid, f'{out[5]} {out[6] or ""}'.strip(), time.perf_counter() - t)
        return (out[5], out[6], out[7]), rid          # result, reject reason, session id

    def issue_pass(g):
        with db.request_connection(pool, w.guard_user) as c:
            ph, enc, masked = crypto.plate_columns(keys, g['plate'])
            vt = rng.choice([1, 2])
            db.call_proc(c, 'sp_issue_guest_pass',
                         (w.guard_user, ph, enc, masked, vt, rng.choice([4, 5]), f'Visitor {rng.randrange(999)}',
                          None, time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() + 86400)), None, None))
            c.commit()

    while True:
        with stats.lock:
            if deadline_count[0] <= 0:
                return
            deadline_count[0] -= 1
        try:
            roll = rng.random()
            if roll < 0.02:                                   # plate the system has never seen
                gate('sp_entry', rng.choice(w.lanes_in), crypto.plate_hmac(keys, random_plate(rng, set())))
                continue
            guest = roll < 0.20 and w.guests
            v = rng.choice(w.guests if guest else w.registered)
            with w.lock:
                inside = w.state[v['plate']] == 'IN'
            card = None if guest else v['card_hmac']
            if not guest and rng.random() < 0.02:
                card = crypto.card_hmac(keys, random_uid(rng))  # unknown card
            if guest and not inside and not v['pass_ok']:
                try:
                    issue_pass(v)
                    v['pass_ok'] = True
                except mysql.connector.Error as e:
                    # Only refusal this workload can cause: another thread let the guest in first.
                    # Anything else (deadlock, connection, crypto, SQL ...) is an unexpected error.
                    if e.sqlstate != '45000' or 'already on campus' not in (e.msg or ''):
                        raise
                    with stats.lock:
                        stats.refused_passes += 1
                    continue
            wrong = rng.random() < 0.02
            proc = 'sp_exit' if inside else 'sp_entry'
            lanes = (w.lanes_in if wrong else w.lanes_out) if inside else (w.lanes_out if wrong else w.lanes_in)
            lane = rng.choice(lanes)
            res, rid = gate(proc, lane, v['plate_hmac'], card)
            if res[0] == 'ACCEPTED':
                with w.lock:
                    w.state[v['plate']] = 'OUT' if inside else 'IN'
                if guest and inside:
                    v['pass_ok'] = False                       # a guest pass is used once
            if rng.random() < 0.02:                            # the gate resends the identical request
                again, _ = gate(proc, lane, v['plate_hmac'], card, rid=rid)
                if again != res:
                    stats.errors['retry gave a different answer'] += 1
            if rng.random() < 0.01:                            # a buggy gate reuses an id for another request
                other = rng.choice(w.registered)
                clash, _ = gate('sp_entry', rng.choice(w.lanes_in), other['plate_hmac'], other['card_hmac'], rid=rid)
                if other is not v and clash != ('REJECTED', 'REQUEST_CONFLICT', None):
                    stats.errors['reused request id was not answered with REQUEST_CONFLICT'] += 1
        except Exception as e:
            stats.errors[type(e).__name__ + ': ' + str(getattr(e, 'msg', e))[:80]] += 1


def check_database(stats):
    root = root_pool()
    problems = []
    with db.request_connection(root, None) as c:
        cur = c.cursor()
        for name, sql in INVARIANTS.items():
            cur.execute(sql)
            if cur.fetchone()[0] != 0:
                problems.append('invariant broken: ' + name)
        ids = list(stats.request_ids)
        logged = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            cur.execute("SELECT COUNT(*) FROM gate_events WHERE request_id IN (%s)" % ','.join(['%s'] * len(chunk)),
                        chunk)
            logged += cur.fetchone()[0]
        if logged != len(ids):
            problems.append(f'gate_events: {logged} rows for {len(ids)} distinct request ids')
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--vehicles', type=int, default=200)
    ap.add_argument('--guests', type=int, default=40)
    ap.add_argument('--requests', type=int, default=2000)
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--seed', type=int, default=None, help='random seed (repeatable workload per thread)')
    ap.add_argument('--ephemeral-keys', action='store_true', help='throwaway keys instead of CF_* keys')
    args = ap.parse_args()

    load_dotenv()
    if args.ephemeral_keys:
        mk = lambda: base64.b64encode(os.urandom(32)).decode()
        keys = crypto.load_keys(dict(CF_HMAC_PLATE_KEY=mk(), CF_HMAC_CARD_KEY=mk(), CF_HMAC_CODE_KEY=mk(),
                                     CF_ENC_KEY=mk(), CF_ENC_KEY_ID='1'))
    else:
        keys = crypto.load_keys()
    rng = random.Random(args.seed)

    with db.request_connection(root_pool(), None) as c:
        cur = c.cursor()
        cur.execute("SELECT VERSION(), DATE_FORMAT(NOW(), '%Y-%m-%d %H:%i')")
        version, now = cur.fetchone()
    print(f'MySQL {version}, server time {now}; {args.vehicles} vehicles, {args.guests} guests, '
          f'{args.requests} requests, {args.threads} threads, seed {args.seed}')

    t0 = time.perf_counter()
    w = seed(args, keys, rng)
    print(f'seeded {len(w.registered)} registered vehicles, {len(w.guests)} guest plates '
          f'in {time.perf_counter() - t0:.1f}s')

    gpw = os.environ.get('CF_DB_PASSWORD_GUARD')
    if gpw:
        account, pw = 'cf_guard', gpw
    else:
        account, pw = config.setup_credentials()
    pool = db.make_pool(account, pw, size=min(args.threads, 32), **conn_kw())
    stats, remaining = Stats(), [args.requests]
    threads = [threading.Thread(target=worker, args=(i, args, keys, w, pool, stats,
                                                     random.Random(None if args.seed is None else args.seed + i),
                                                     remaining))
               for i in range(args.threads)]
    t0 = time.perf_counter()
    for t in threads: t.start()
    for t in threads: t.join()
    elapsed = time.perf_counter() - t0

    lat = sorted(stats.latency)
    pct = lambda p: lat[min(len(lat) - 1, int(p * len(lat)))] * 1000 if lat else 0
    print(f'{len(lat)} gate calls as {account} with {args.threads} threads in {elapsed:.1f}s '
          f'= {len(lat) / elapsed:.0f}/s; latency p50 {pct(.5):.1f} ms, p95 {pct(.95):.1f} ms, p99 {pct(.99):.1f} ms')
    for outcome, n in stats.results.most_common():
        print(f'  {n:7d}  {outcome}')
    conflicts = stats.results['REJECTED REQUEST_CONFLICT']
    print(f'{args.requests} iterations = {len(stats.request_ids)} distinct request ids '
          f'+ {stats.refused_passes} guest passes refused before any gate call (guest already on campus)'
          f' + {sum(stats.errors.values())} errors')
    print(f'{len(lat) - len(stats.request_ids)} calls reused an id: '
          f'{len(lat) - len(stats.request_ids) - conflicts} identical retries, {conflicts} conflicts')
    for err, n in stats.errors.most_common():
        print(f'  error x{n}: {err}')
    problems = check_database(stats)
    for p in problems:
        print('FAIL |', p)
    unexpected = sum(stats.errors.values())
    if unexpected:
        print(f'FAIL | {unexpected} unexpected errors')
    ok = not problems and not unexpected
    print('PASS | state invariants hold, every request logged once' if ok else 'simulation FAILED')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
