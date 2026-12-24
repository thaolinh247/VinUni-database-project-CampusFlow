"""Synthetic history for reports and benchmarks: exactly --events gate_events over --months.

    python3 sim/generate_history.py --events 10000
    python3 sim/generate_history.py --events 100000

Needs a freshly built database (schema, seed, procedures, triggers, views, roles).
Writes directly as the setup account, with explicit past timestamps.
Plate / card HMACs are random bytes: fine for benchmarks, not usable at a real gate.
"""
import argparse
import bisect
import datetime as dt
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))), 'app'))
import config  # noqa: E402

H = dt.timedelta(hours=1)
M = dt.timedelta(minutes=1)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--events', type=int, default=10000)
    ap.add_argument('--months', type=int, default=12)
    ap.add_argument('--vehicles', type=int, default=800)
    ap.add_argument('--guests', type=int, default=400)
    ap.add_argument('--end', default='2026-12-24 12:00',
                    help='history ends here (fixed = repeatable)')
    ap.add_argument('--seed', type=int, default=42)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    end = dt.datetime.strptime(a.end, '%Y-%m-%d %H:%M')
    start = (end - dt.timedelta(days=round(a.months * 30.44))
             ).replace(hour=0, minute=0)

    cn = config.connect()
    cur = cn.cursor()

    def rows(sql):
        cur.execute(sql)
        return cur.fetchall()

    def insert(table, cols, data):
        sql = f"INSERT INTO {table} ({cols}) VALUES ({','.join(['%s'] * len(cols.split(',')))})"
        for i in range(0, len(data), 2000):
            cur.executemany(sql, data[i:i + 2000])

    def next_id(table, col):
        return rows(f'SELECT COALESCE(MAX({col}), 0) + 1 FROM {table}')[0][0]

    if rows('SELECT COUNT(*) FROM gate_events')[0][0] or rows('SELECT COUNT(*) FROM parking_sessions')[0][0]:
        sys.exit(
            'Database already has gate data. Rebuild it first (schema.sql, seed, ...).')

    # ---------- lookups ----------
    ptype = {n: i for i, n in rows(
        'SELECT person_type_id, name FROM person_types')}
    vtype = {n: i for i, n in rows(
        'SELECT vehicle_type_id, name FROM vehicle_types')}
    lanes = rows(
        'SELECT l.lane_id, l.direction, g.gate_name FROM gate_lanes l JOIN gates g USING (gate_id)')
    in_lanes = {g: i for i, d, g in lanes if d == 'IN'}
    out_lanes = {g: i for i, d, g in lanes if d == 'OUT'}
    gates = ['Main gate', 'Side gate']
    delivery_policy, delivery_dwell = rows(
        "SELECT policy_id, max_dwell_minutes FROM access_policies "
        f"WHERE person_type_id = {ptype['DELIVERY']} AND action = 'ALLOW'")[0]

    def pick_gate():
        return rng.choices(gates, [70, 30])[0]

    def rand_vtype():
        return vtype['MOTORCYCLE'] if rng.random() < 0.85 else vtype['CAR']

    # ---------- people, vehicles, permits, cards ----------
    pid, vid = next_id('persons', 'person_id'), next_id(
        'vehicles', 'vehicle_id')
    permit_id, card_id = next_id(
        'permits', 'permit_id'), next_id('cards', 'card_id')

    def add_person(name, type_name):
        nonlocal pid
        insert('persons', 'person_id,person_type_id,full_name,email',
               [(pid, ptype[type_name], name, f'hist.{pid}@gen.local')])
        pid += 1
        return pid - 1

    guard_person = add_person('History guard', 'FACULTY_STAFF')
    cur.execute("INSERT INTO app_users (person_id, username, password_hash, role) "
                "VALUES (%s, 'hist.guard', '!', 'GUARD')", (guard_person,))
    guard = cur.lastrowid

    owners, persons, vehicles, permits, cards = [], [], [], [], []
    for i in range(a.vehicles):
        t = ptype[rng.choices(
            ['STUDENT', 'TRAINEE', 'FACULTY_STAFF'], [70, 10, 20])[0]]
        persons.append((pid + i, t, f'Owner {i}', f'hist.{pid + i}@gen.local'))
        vehicles.append((vid + i, rand_vtype(), pid + i, rng.randbytes(32),
                        rng.randbytes(40), f'30A-***{i % 100:02d}'))
        permits.append((permit_id + i, vid + i, start - dt.timedelta(days=30)))
        cards.append((card_id + i, pid + i, rng.randbytes(32),
                     start - dt.timedelta(days=30)))
        owners.append(dict(vid=vid + i, permit=permit_id +
                      i, card=card_id + i, ptype=t))
    guests = [vid + a.vehicles + i for i in range(a.guests)]
    guest_vehicles = [(v, rand_vtype(), None, rng.randbytes(32), rng.randbytes(40), f'29B-***{v % 100:02d}')
                      for v in guests]
    insert('persons', 'person_id,person_type_id,full_name,email', persons)
    insert('vehicles', 'vehicle_id,vehicle_type_id,owner_person_id,plate_hmac,plate_enc,plate_masked',
           vehicles + guest_vehicles)
    insert('permits', 'permit_id,vehicle_id,valid_from', permits)
    insert('cards', 'card_id,person_id,card_uid_hmac,issued_at', cards)

    # ---------- entry times: busy weekdays, rush hours, gates open 06:00-22:00 ----------
    days = [start + dt.timedelta(days=i)
            for i in range((end - start).days + 1)]
    day_w = [{5: .35, 6: .2}.get(d.weekday(), 1.0) for d in days]
    hours = list(range(6, 22))
    hour_w = [4, 20, 18, 8, 5, 5, 12, 10, 5, 4, 4, 5, 4, 3, 2, 1]

    def rand_time():
        while True:
            d = rng.choices(days, day_w)[0]
            t = d.replace(hour=rng.choices(hours, hour_w)[
                          0]) + dt.timedelta(seconds=rng.randrange(3600))
            if t < end:
                return t

    n_sessions = int(a.events * 0.95) // 2
    entries = sorted(rand_time() for _ in range(n_sessions))

    # ---------- sessions ----------
    sid, pass_id = next_id('parking_sessions', 'session_id'), next_id(
        'guest_passes', 'guest_pass_id')
    busy = {}          # vehicle -> (entry times, exit times), in time order

    def is_inside(v, t):
        ins, outs = busy.get(v, ([], []))
        i = bisect.bisect_right(ins, t) - 1
        return i >= 0 and t < outs[i] + M

    def free_vehicle(pool, key, t):
        while True:
            x = rng.choice(pool)
            _, outs = busy.get(key(x), ([], []))
            if not outs or outs[-1] + M < t:
                return x

    sessions, passes, events, alerts, visits = [], [], [], [], []

    for entry in entries:
        guest = rng.random() < 0.15
        permit = pass_ref = card = policy = dwell_limit = None
        override = False
        if guest:
            v = free_vehicle(guests, lambda x: x, entry)
            kind = 'DELIVERY' if rng.random() < 0.5 else 'VISITOR'
            person_type = ptype[kind]
            pass_ref, pass_id = pass_id, pass_id + 1
            passes.append((pass_ref, v, person_type, guard, f'Guest {pass_ref}',
                           entry - 5 * M, entry + 24 * H))
            if kind == 'DELIVERY':
                policy, dwell_limit = delivery_policy, delivery_dwell
                stay = rng.randint(5, 45) * M
            else:
                stay = rng.randint(20, 240) * M
        else:
            o = free_vehicle(owners, lambda x: x['vid'], entry)
            v, permit, person_type = o['vid'], o['permit'], o['ptype']
            override = rng.random() < 0.01
            card = None if override else o['card']
            stay = min(rng.lognormvariate(5.4, 0.6), 720) * M
        gate_in = pick_gate()
        exit_ = entry + stay
        closed = exit_ < end
        gate_out = gate_in if rng.random(
        ) < 0.75 else gates[1 - gates.index(gate_in)]
        sessions.append((sid, v, permit, pass_ref, card, in_lanes[gate_in],
                         out_lanes[gate_out] if closed else None, policy, person_type, dwell_limit,
                         entry, exit_ if closed else None))
        ins, outs = busy.setdefault(v, ([], []))
        ins.append(entry)
        outs.append(exit_ if closed else dt.datetime.max - M)

        guard_id, reason = (guard, 'Forgot card') if override else (None, None)
        ev = dict(lane=in_lanes[gate_in], vid=v, sid=sid, card=card, gp=pass_ref, guard=guard_id,
                  dir='IN', reason=None, override=reason, t=entry,
                  alert='MANUAL_OVERRIDE' if override else None)
        events.append(ev)
        if closed:
            events.append(dict(ev, lane=out_lanes[gate_out], dir='OUT', t=exit_,
                               guard=None, override=None, alert=None))
        if dwell_limit and entry + dwell_limit * M < min(exit_, end):
            alerts.append((sid, None, 'OVERSTAY', entry + dwell_limit * M))
        visits.append((sid, v, entry, exit_, card))
        sid += 1

    # ---------- rejected scans fill up to exactly --events ----------
    all_v = [o['vid'] for o in owners]
    by_vid = {o['vid']: o for o in owners}
    duplicated = set()
    while len(events) < a.events:
        kind = rng.choices(['UNKNOWN_VEHICLE', 'UNKNOWN_CARD', 'NO_OPEN_SESSION', 'DUPLICATE_ENTRY'],
                           [35, 35, 15, 15])[0]
        ev = dict(vid=None, sid=None, card=None, gp=None, guard=None, override=None, dir='IN',
                  reason=kind, alert=None)
        gate = pick_gate()
        if kind == 'DUPLICATE_ENTRY':
            s, v, entry, exit_, card = rng.choice(visits)
            t = entry + dt.timedelta(seconds=rng.randint(20, 240))
            if t >= min(exit_, end):
                continue
            ev.update(vid=v, sid=s, card=card, t=t)
            if s not in duplicated:
                duplicated.add(s)
                ev['alert'] = 'DUPLICATE_ENTRY'
        else:
            t = rand_time()
            ev['t'] = t
            if kind != 'UNKNOWN_VEHICLE':
                v = rng.choice(all_v)
                if is_inside(v, t):
                    continue
                ev['vid'] = v
                if kind == 'NO_OPEN_SESSION':
                    ev.update(
                        dir='OUT', card=by_vid[v]['card'], alert='EXIT_WITHOUT_SESSION')
        ev['lane'] = (in_lanes if ev['dir'] == 'IN' else out_lanes)[gate]
        events.append(ev)

    # ---------- write, events in time order so event_id grows with event_time ----------
    events.sort(key=lambda e: e['t'])
    eid = next_id('gate_events', 'event_id')
    event_rows = []
    for i, e in enumerate(events):
        event_rows.append((eid + i, f'hist-{a.seed}-{i}', e['lane'], e['vid'], e['sid'], e['card'], e['gp'],
                           e['guard'], e['dir'], 'REJECTED' if e['reason'] else 'ACCEPTED', e['reason'],
                           e['override'], e['t']))
        if e['alert']:
            alerts.append((e['sid'], eid + i, e['alert'], e['t']))

    alert_rows = []
    for s, ev_id, kind, t in sorted(alerts, key=lambda x: x[3]):
        done = t + rng.randint(2, 180) * M
        ok = done < end and rng.random() < 0.9
        alert_rows.append(
            (s, ev_id, kind, t, done if ok else None, guard if ok else None))

    insert('guest_passes', 'guest_pass_id,vehicle_id,person_type_id,issued_by,visitor_name,issued_at,valid_until',
           passes)
    insert('parking_sessions', 'session_id,vehicle_id,permit_id,guest_pass_id,entry_card_id,entry_lane_id,'
           'exit_lane_id,policy_id,applied_person_type_id,applied_max_dwell_minutes,entry_time,exit_time',
           sessions)
    insert('gate_events', 'event_id,request_id,lane_id,vehicle_id,session_id,card_id,guest_pass_id,'
           'guard_user_id,direction,result,reject_reason,override_reason,event_time', event_rows)
    insert('alerts', 'session_id,event_id,alert_type,created_at,resolved_at,resolved_by', alert_rows)
    cn.commit()
    rows('ANALYZE TABLE parking_sessions, gate_events, alerts, vehicles')
    print(f'{len(event_rows)} gate_events, {len(sessions)} sessions, {len(alert_rows)} alerts, '
          f'{events[0]["t"]:%Y-%m-%d} .. {events[-1]["t"]:%Y-%m-%d}')


if __name__ == '__main__':
    main()
