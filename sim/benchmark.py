"""EXPLAIN ANALYZE for the report queries. Saves plans and prints a result table.

    python sim/benchmark.py before_10k
    python sim/benchmark.py before_100k

Read-only. Needs data from sim/generate_history.py (fixed history, so date ranges are fixed).
"""
import os
import re
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'app'))
import config  # noqa: E402

NOV = "{col} >= '2026-11-01' AND {col} < '2026-12-01'"
ENTRY, EXIT, EVENT = (NOV.format(col=c)
                      for c in ('entry_time', 'exit_time', 'event_time'))

QUERIES = {
    'Q1 daily traffic, one month': f"""
        SELECT d, gate, COUNT(*) FROM (
          SELECT DATE(entry_time) AS d, entry_gate AS gate FROM v_an_sessions WHERE {ENTRY}
          UNION ALL
          SELECT DATE(exit_time), exit_gate FROM v_an_sessions WHERE {EXIT}) t
        GROUP BY d, gate""",
    'Q2 monthly traffic, all data': """
        SELECT m, gate, COUNT(*) FROM (
          SELECT DATE_FORMAT(entry_time, '%Y-%m') AS m, entry_gate AS gate FROM v_an_sessions
          UNION ALL
          SELECT DATE_FORMAT(exit_time, '%Y-%m'), exit_gate FROM v_an_sessions
          WHERE exit_time IS NOT NULL) t
        GROUP BY m, gate""",
    'Q3 peak hours, one month': f"""
        SELECT HOUR(entry_time) AS h, COUNT(*) AS n FROM v_an_sessions
        WHERE {ENTRY} GROUP BY h ORDER BY n DESC""",
    'Q4 dwell time, one month': f"""
        SELECT person_type, AVG(dwell_minutes), SUM(overstayed) FROM v_an_sessions
        WHERE {ENTRY} AND exit_time IS NOT NULL GROUP BY person_type""",
    'Q5 cross-gate, one month': f"""
        SELECT entry_gate, exit_gate, COUNT(*) FROM v_an_sessions
        WHERE {ENTRY} AND cross_gate = 1 GROUP BY entry_gate, exit_gate""",
    'Q6 on campus now': """
        SELECT vehicle_type, person_type, COUNT(*) FROM v_an_sessions
        WHERE exit_time IS NULL GROUP BY vehicle_type, person_type""",
    'Q7 rejected scans, one month': f"""
        SELECT reject_reason, COUNT(*) FROM v_an_events
        WHERE result = 'REJECTED' AND {EVENT} GROUP BY reject_reason""",
    'Q8 open alerts': """
        SELECT * FROM v_guard_open_alerts ORDER BY alert_id DESC LIMIT 50""",
}

cn = config.connect()
cur = cn.cursor()


def run(sql):
    cur.execute(sql)
    return cur.fetchall()


def rows_read():
    return sum(int(v) for _, v in run("SHOW SESSION STATUS LIKE 'Handler_read%'"))


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else 'run'
    version = run('SELECT VERSION()')[0][0]
    events = run('SELECT COUNT(*) FROM gate_events')[0][0]
    indexes = run("SELECT table_name, index_name FROM information_schema.statistics "
                  "WHERE table_schema = DATABASE() AND seq_in_index = 1 "
                  "AND table_name IN ('parking_sessions', 'gate_events', 'alerts') ORDER BY 1, 2")
    run('ANALYZE TABLE parking_sessions, gate_events, alerts, vehicles')
    a = rows_read()
    overhead = rows_read() - a

    plans = [f'MySQL {version}, {events} gate_events',
             'Indexes: ' + ', '.join(f'{t}.{i}' for t, i in indexes)]
    table = [f'{"query":32} {"median ms":>10} {"rows read":>10} {"rows out":>9}']
    for name, sql in QUERIES.items():
        run(sql)  # warm-up, not measured
        before = rows_read()
        out = len(run(sql))
        read = rows_read() - before - overhead
        times = []
        for _ in range(3):
            plan = run('EXPLAIN ANALYZE ' + sql)[0][0]
            times.append(
                float(re.search(r'actual time=[\d.e+-]+\.\.([\d.e+-]+)', plan).group(1)))
        table.append(
            f'{name:32} {statistics.median(times):10.1f} {read:10} {out:9}')
        plans.append(f'\n===== {name} =====\n{sql}\n\n{plan}')

    folder = os.path.join(ROOT, 'docs', 'benchmark')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, label + '.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(table + [''] + plans) + '\n')
    print(f'MySQL {version}, {events} gate_events')
    print('\n'.join(table))
    print('saved', path)


if __name__ == '__main__':
    main()
