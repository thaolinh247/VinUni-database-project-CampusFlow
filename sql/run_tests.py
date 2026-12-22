import re, sys, mysql.connector
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: host / socket / credentials from env or .env)
src = open(sys.argv[1]).read()
conn = config.connect(autocommit=True)
cur = conn.cursor()
# split into statements: a statement ends at ';' followed by optional comment then newline
stmts, buf = [], []
for line in src.splitlines():
    if line.strip().startswith('--') and not buf: continue
    buf.append(line)
    if re.search(r';\s*(--.*)?$', line):
        stmts.append('\n'.join(buf)); buf = []
bad = 0
for s in stmts:
    expect_fail = 'EXPECT FAIL' in s
    sql = re.sub(r'--.*$', '', s, flags=re.M).strip().rstrip(';')
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.with_rows else None
        ok = not expect_fail
        msg = 'succeeded' + (f' {rows}' if rows else '')
    except mysql.connector.Error as e:
        ok = expect_fail; msg = f'error {e.errno}: {e.msg}'
    if not ok: bad += 1
    first = ' '.join(sql.split())[:80]
    tag = re.search(r'EXPECT FAIL: (.*)', s)
    print(('PASS' if ok else 'FAIL'), '|', (tag.group(1) if tag else first), '|', msg[:110])
print('FAILED CHECKS:', bad)
