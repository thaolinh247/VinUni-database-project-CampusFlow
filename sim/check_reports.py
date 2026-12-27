"""Check the FR12 / FR14 / FR15 reports against totals recomputed from the base tables.

    python3 sim/check_reports.py

Read-only. Needs data, normally from sim/generate_history.py, and no gate traffic while it runs.
Runs every statement of sql/reports_traffic.sql and sql/check_reports.sql, and recomputes each
result in Python from parking_sessions, gate_events, alerts and the lookup tables, without the
analyst views. Exits with code 1 if a report differs.
"""
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'app'))
import config  # noqa: E402

cn = config.connect()
cur = cn.cursor()


def rows(sql):
    cur.execute(sql)
    return cur.fetchall()


def statements(name):
    with open(os.path.join(ROOT, 'sql', name), encoding='utf-8') as f:
        text = re.sub(r'--[^\n]*', '', f.read())
    parts = [s.strip() for s in text.split(';')]
    return [s for s in parts if s and not s.upper().startswith('USE ')]


def rnd(value, digits=0):
    """ROUND() of MySQL: half away from zero."""
    if value is None:
        return None
    value = Fraction(value)
    q = Decimal(abs(value).numerator) / Decimal(abs(value).denominator)
    q = q.quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)
    return -q if value < 0 else q


def minutes(a, b):
    return (b - a) // timedelta(minutes=1)


def plain(row):
    return tuple(Decimal(str(v)) if isinstance(v, (int, float, Decimal)) else
                 v if v is None else str(v) for v in row)


# ---------- base tables ----------
GATE = dict(rows('SELECT l.lane_id, g.gate_name FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id'))
PTYPE = dict(rows('SELECT person_type_id, name FROM person_types'))
VTYPE = dict(rows('SELECT v.vehicle_id, t.name FROM vehicles v '
                  'JOIN vehicle_types t ON t.vehicle_type_id = v.vehicle_type_id'))
# (vehicle type, person type, entry gate, exit gate, entry time, exit time, dwell limit)
SESSIONS = [(VTYPE[v], PTYPE[p], GATE[i], GATE.get(o), t_in, t_out, limit)
            for v, p, i, o, t_in, t_out, limit in rows(
                'SELECT vehicle_id, applied_person_type_id, entry_lane_id, exit_lane_id, '
                'entry_time, exit_time, applied_max_dwell_minutes FROM parking_sessions')]
MOVES = []          # (time, gate, vehicle type, person type, 1 = entry / 0 = exit)
for vt, pt, g_in, g_out, t_in, t_out, _limit in SESSIONS:
    MOVES.append((t_in, g_in, vt, pt, 1))
    if t_out is not None:
        MOVES.append((t_out, g_out, vt, pt, 0))


# ---------- expected results ----------
def detail(period):
    """{(period, gate, vehicle type, person type): [exits, entries]}"""
    out = defaultdict(lambda: [0, 0])
    for t, gate, vt, pt, is_entry in MOVES:
        out[period(t), gate, vt, pt][is_entry] += 1
    return out


def daily_detail():
    d = detail(lambda t: t.date())
    keys = sorted(d, key=lambda k: (-k[0].toordinal(), k[1:]))[:30]
    return [(*k, d[k][1], d[k][0]) for k in keys]


def daily_average():
    n = Counter((t.date(), gate) for t, gate, *_ in MOVES)
    keys = sorted(n, key=lambda k: (-k[0].toordinal(), k[1]))[:14]
    return [(d, g, n[d, g], rnd(Fraction(sum(n[d - timedelta(days=i), g] for i in range(7)), 7), 1))
            for d, g in keys]


def monthly_detail():
    d = detail(lambda t: t.strftime('%Y-%m'))
    return [(*k, d[k][1], d[k][0]) for k in d]


def monthly_change():
    n = Counter((t.year, t.month, gate) for t, gate, *_ in MOVES)
    out, previous, running = [], {}, Counter()
    for y, m, g in sorted(n):
        total = n[y, m, g]
        running[y, g] += total
        change = rnd(Fraction(100 * (total - previous[g]), previous[g]), 1) if g in previous else None
        out.append((y, m, g, total, change, running[y, g]))
        previous[g] = total
    return out


def yearly_detail():
    d = detail(lambda t: t.year)
    year = Counter(t.year for t, *_ in MOVES)
    return [(*k, d[k][1], d[k][0], rnd(Fraction(100 * sum(d[k]), year[k[0]]), 1)) for k in d]


def on_campus():
    return [(*k, n) for k, n in Counter((s[0], s[1]) for s in SESSIONS if s[5] is None).items()]


def monthly_entries():
    n = Counter((s[4].strftime('%Y-%m'), s[2]) for s in SESSIONS)
    out, previous = [], {}
    for m, g in sorted(n):
        out.append((m, g, n[m, g], n[m, g] - previous[g] if g in previous else None))
        previous[g] = n[m, g]
    return out


def peak_hours():
    return list(Counter(s[4].hour for s in SESSIONS).items())


def dwell_time():
    groups = defaultdict(list)
    for s in SESSIONS:
        if s[5] is not None:
            groups[s[1]].append((minutes(s[4], s[5]),
                                 s[6] is not None and s[5] > s[4] + timedelta(minutes=s[6])))
    return [(pt, rnd(Fraction(sum(m for m, _ in g), len(g))), sum(over for _, over in g))
            for pt, g in groups.items()]


def cross_gate():
    return [(*k, n) for k, n in Counter((s[2], s[3]) for s in SESSIONS if s[3] and s[2] != s[3]).items()]


def delivery():
    return list(Counter(s[4].strftime('%Y-%m') for s in SESSIONS if s[1] == 'DELIVERY').items())


def rejected():
    return list(Counter(r for res, r in rows('SELECT result, reject_reason FROM gate_events')
                        if res == 'REJECTED').items())


def alert_times():
    groups = defaultdict(list)
    for kind, created, resolved in rows('SELECT alert_type, created_at, resolved_at FROM alerts'):
        groups[kind].append(None if resolved is None else minutes(created, resolved))
    out = []
    for kind, g in groups.items():
        done = [m for m in g if m is not None]
        out.append((kind, len(g), rnd(Fraction(sum(done), len(done))) if done else None))
    return out


REPORTS = {     # in the order of the statements in each file
    'reports_traffic.sql': [
        ('FR14 daily detail', daily_detail), ('FR14 daily total, 7-day average', daily_average),
        ('FR14 monthly detail', monthly_detail), ('FR14 monthly change, running total', monthly_change),
        ('FR14 yearly detail, share', yearly_detail)],
    'check_reports.sql': [
        ('FR12 vehicles on campus', on_campus), ('FR14 monthly entries, change', monthly_entries),
        ('FR15 peak hours', peak_hours), ('FR15 dwell time, overstays', dwell_time),
        ('FR15 cross-gate exits', cross_gate), ('FR15 delivery traffic', delivery),
        ('Rejected scans', rejected), ('Alerts', alert_times)],
}


def same(name, got, expected):
    got, expected = [plain(r) for r in got], [plain(r) for r in expected]
    if name == 'FR15 peak hours':       # top 5: any order among equal counts
        top = sorted((n for _h, n in expected), reverse=True)[:5]
        return [n for _h, n in got] == top and set(got) <= set(expected)
    return Counter(got) == Counter(expected)


def main():
    if not SESSIONS:
        sys.exit('No parking sessions: run sim/generate_history.py first.')
    events = rows('SELECT COUNT(*) FROM gate_events')[0][0]
    print(f"MySQL {rows('SELECT VERSION()')[0][0]}, {events} gate_events, {len(SESSIONS)} sessions")
    failed = total = 0
    for file, checks in REPORTS.items():
        found = statements(file)
        if len(found) != len(checks):
            sys.exit(f'{file}: {len(found)} statements, expected {len(checks)}; update REPORTS')
        for sql, (name, expected) in zip(found, checks):
            got = rows(sql)
            ok = same(name, got, expected())
            print(f"{'PASS' if ok else 'FAIL'} | {name} ({len(got)} rows)")
            total, failed = total + 1, failed + (not ok)
    print(f'{total - failed} passed, {failed} failed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
