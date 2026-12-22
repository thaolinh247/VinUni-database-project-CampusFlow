"""Export the live campusflow schema as DBML for dbdiagram.io (types, PK, NOT NULL,
UNIQUE, composite FKs, generated columns and CHECKs as notes, table groups)."""
import mysql.connector
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'app'))
import config  # noqa: E402  (app/config.py: host / socket / credentials from env or .env)

c = config.connect(database_name='information_schema')


def q(sql, *a):
    cur = c.cursor(); cur.execute(sql, a); return cur.fetchall()


def s(v):
    return v.decode() if isinstance(v, (bytes, bytearray)) else v


GROUPS = {
    'People_and_accounts': ['person_types', 'persons', 'app_users'],
    'Vehicles_and_credentials': ['vehicle_types', 'vehicles', 'permits', 'cards', 'access_codes'],
    'Gates_and_policies': ['gates', 'gate_lanes', 'access_policies'],
    'Guests_and_restrictions': ['guest_passes', 'blacklist'],
    'Gate_activity': ['parking_sessions', 'gate_events'],
    'Monitoring': ['alerts', 'audit_logs'],
}
COLORS = {'People_and_accounts': '#3498DB', 'Vehicles_and_credentials': '#27AE60',
          'Gates_and_policies': '#8E44AD', 'Guests_and_restrictions': '#E67E22',
          'Gate_activity': '#C0392B', 'Monitoring': '#7F8C8D'}
NOTES = {
    'vehicles': 'A row never changes owner (trigger). Sale = RETIRED old row + new row. active_plate UNIQUE => one ACTIVE row per plate.',
    'permits': 'Holder = the vehicle owner (no person column). Only for vehicles with an owner. Non-revoked permits of one vehicle never overlap (triggers).',
    'access_codes': 'valid_flag = 1 while unused and unrevoked. UNIQUE(vehicle_id, valid_flag) => at most one valid code per vehicle. Issuer = the vehicle owner (no issuer column); only for vehicles with an owner (trigger).',
    'parking_sessions': 'One visit. open_flag = 1 while open => one open session per vehicle. Exactly one of permit / guest pass. applied_person_type_id and applied_max_dwell_minutes = values captured at entry.',
    'gate_events': 'Every gate request, accepted or rejected. Append-only. presented_code_id = code scanned; code_id = same code only if it belongs to the vehicle. guard_user_id = guard who made an override.',
    'alerts': 'One alert per session per type, except MANUAL_OVERRIDE and CODE_LOCKED (dedupe_session_id).',
    'guest_passes': 'Only for vehicles without an owner; recognised by plate. Single-use (UNIQUE on parking_sessions.guest_pass_id).',
    'access_policies': 'NULL person/vehicle type or gate = any. Both times NULL = all day; time_from > time_to crosses midnight. Only ACTIVE policies apply; a policy used by sessions cannot be edited (trigger).',
}

order = [t for g in GROUPS.values() for t in g]
out = ['// CampusFlow — generated from schema.sql (MySQL). Paste into https://dbdiagram.io',
       'Project campusflow {', "  database_type: 'MySQL'", '}', '']

for t in order:
    cols = q("""select column_name, column_type, is_nullable, column_key, extra, generation_expression
                from columns where table_schema='campusflow' and table_name=%s order by ordinal_position""", t)
    pk = [r[0] for r in q("""select column_name from key_column_usage where table_schema='campusflow'
                              and table_name=%s and constraint_name='PRIMARY'""", t)]
    uniq = q("""select index_name, group_concat(column_name order by seq_in_index), count(*) from statistics
                where table_schema='campusflow' and table_name=%s and non_unique=0 and index_name<>'PRIMARY'
                group by index_name""", t)
    single_unique = {u[1] for u in uniq if u[2] == 1}
    out.append(f'Table {t} {{')
    for name, typ, nul, key, extra, gen in cols:
        typ = s(typ).replace(' unsigned', '')
        typ_out = f'"{typ}"' if ('(' in typ and ("'" in typ or ',' in typ)) else typ
        settings = []
        if name in pk and len(pk) == 1: settings.append('pk')
        if 'auto_increment' in extra: settings.append('increment')
        if nul == 'NO' and name not in pk: settings.append('not null')
        if name in single_unique: settings.append('unique')
        gen = s(gen)
        if gen:
            g = gen.replace('`', '').replace("_latin1\\'", "'").replace("\\'", "'").replace("_utf8mb4'", "'")
            settings.append(f"note: 'GENERATED: {g.replace(chr(39), chr(34))}'")
        out.append(f'  {name} {typ_out}' + (f' [{", ".join(settings)}]' if settings else ''))
    multi = [u for u in uniq if u[2] > 1]
    if multi:
        out.append('  indexes {')
        for u in multi:
            out.append(f'    ({u[1].replace(",", ", ")}) [unique, name: \'{u[0]}\']')
        out.append('  }')
    checks = [r[0] for r in q("""select cc.check_clause from check_constraints cc join table_constraints tc
                                 on tc.constraint_schema=cc.constraint_schema and tc.constraint_name=cc.constraint_name
                                 where tc.table_schema='campusflow' and tc.table_name=%s and tc.constraint_type='CHECK'""", t)]
    note = NOTES.get(t, '')
    if checks:
        cl = [k.replace('`', '').replace('_utf8mb4', '').replace('_latin1', '').replace("\\'", "'") for k in checks]
        note += ('\n\n' if note else '') + 'CHECK:\n' + '\n'.join('- ' + x for x in cl)
    if note:
        out.append("  Note: '''" + note.replace("'''", '"') + "'''")
    out.append('}')
    out.append('')

# references (composite ones too)
fks = q("""select table_name, constraint_name, group_concat(column_name order by ordinal_position),
                  referenced_table_name, group_concat(referenced_column_name order by ordinal_position)
           from key_column_usage where table_schema='campusflow' and referenced_table_name is not null
           group by table_name, constraint_name, referenced_table_name order by table_name, constraint_name""")
for tbl, name, colz, rt, rcolz in fks:
    a = colz.split(','); b = rcolz.split(',')
    left = f'{tbl}.{a[0]}' if len(a) == 1 else f'{tbl}.({", ".join(a)})'
    right = f'{rt}.{b[0]}' if len(b) == 1 else f'{rt}.({", ".join(b)})'
    out.append(f'Ref {name}: {left} > {right}')
out.append('')
for g, ts in GROUPS.items():
    out.append(f'TableGroup {g} [color: {COLORS[g]}] {{')
    out += [f'  {t}' for t in ts]
    out.append('}')
print('\n'.join(out))
