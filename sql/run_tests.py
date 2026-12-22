"""Runs a file of SQL statements and checks each one (used for test_constraints.sql).

A statement must succeed, unless it carries a comment
    -- EXPECT FAIL <errno> <name>: <description>
Then it must fail with that MySQL error number and <name> in the message: a constraint name, a
column, or a quoted trigger message. A statement that fails for another reason (a typo, a
missing privilege, another constraint) is a FAIL. Exit code 1 if any check fails.
"""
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
    tag = re.search(r'EXPECT FAIL (\d+) (?:"([^"]+)"|(\w+)): (.*)', s)
    if expect_fail and not tag:
        sys.exit('EXPECT FAIL without "<errno> <name>:" in: ' + s)
    sql = re.sub(r'--.*$', '', s, flags=re.M).strip().rstrip(';')
    try:
        cur.execute(sql)
        rows = cur.fetchall() if cur.with_rows else None
        ok = not expect_fail
        msg = 'succeeded' + (f' {rows}' if rows else '')
    except mysql.connector.Error as e:
        ok = expect_fail and e.errno == int(tag[1]) and (tag[2] or tag[3]) in e.msg
        msg = f'error {e.errno}: {e.msg}'
        if expect_fail and not ok: msg = f'expected {tag[1]} {tag[2] or tag[3]}, got {msg}'
    if not ok: bad += 1
    first = ' '.join(sql.split())[:80]
    print(('PASS' if ok else 'FAIL'), '|', (tag[4] if tag else first), '|', msg if not ok else msg[:110])
print('FAILED CHECKS:', bad)
sys.exit(1 if bad else 0)
