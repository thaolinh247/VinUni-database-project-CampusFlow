"""Dump the live campusflow schema as compact markdown so the doc always matches schema.sql."""
import mysql.connector
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: host / socket / credentials from env or .env)
c = config.connect(database_name='information_schema')
q = lambda sql, *a: (cur := c.cursor()).execute(sql, a) or cur.fetchall()
order = ['person_types','persons','app_users','vehicle_types','vehicles','permits','cards','access_codes',
         'gates','gate_lanes','access_policies','guest_passes','blacklist','parking_sessions','gate_events',
         'alerts','audit_logs']
out = []
for t in order:
    cols = q("select column_name, column_type, is_nullable, extra from columns where table_schema='campusflow' and table_name=%s order by ordinal_position", t)
    pk = [r[0] for r in q("select column_name from key_column_usage where table_schema='campusflow' and table_name=%s and constraint_name='PRIMARY' order by ordinal_position", t)]
    parts = []
    for name, typ, nul, extra in cols:
        typ = typ.decode() if isinstance(typ, bytes) else typ
        s = f"_{name}_" if name in pk else name
        s += f" {typ.replace(' unsigned','')}"
        if nul == 'YES': s += " NULL"
        if 'STORED GENERATED' in extra or 'VIRTUAL GENERATED' in extra: s += " GENERATED"
        parts.append(s)
    out.append(f"- **{t}**({', '.join(parts)})")
    uq = q("""select index_name, group_concat(column_name order by seq_in_index) from statistics
              where table_schema='campusflow' and table_name=%s and non_unique=0 and index_name<>'PRIMARY'
              group by index_name""", t)
    if uq: out.append("  - UNIQUE: " + "; ".join(f"({u[1]})" for u in uq))
    fks = q("""select constraint_name, group_concat(column_name order by ordinal_position),
                      referenced_table_name, group_concat(referenced_column_name order by ordinal_position)
               from key_column_usage where table_schema='campusflow' and table_name=%s and referenced_table_name is not null
               group by constraint_name, referenced_table_name""", t)
    if fks: out.append("  - FK: " + "; ".join(f"({f[1]}) → {f[2]}({f[3]})" for f in fks))
    cks = q("""select cc.check_clause from check_constraints cc join table_constraints tc
               on tc.constraint_schema=cc.constraint_schema and tc.constraint_name=cc.constraint_name
               where tc.table_schema='campusflow' and tc.table_name=%s and tc.constraint_type='CHECK'""", t)
    if cks: out.append("  - CHECK: " + "; ".join(k[0].replace('`','').replace("_utf8mb4",'').replace("_latin1",'').replace("\\'","'") for k in cks))
print("\n".join(out))
