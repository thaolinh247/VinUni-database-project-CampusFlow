"""Overview ERD on a hand-made grid: straight horizontal / vertical lines only.
Cardinalities come from campusflow.dbml. Usage (from docs/erd/figures): python3 erd_overview.py ../campusflow.dbml .   (needs PyMuPDF: pip install pymupdf)"""
import re, sys, pymupdf as mu
src = open(sys.argv[1], encoding='utf8').read(); out = sys.argv[2]
OPT = {(t, c): o for t, b in re.findall(r'^Table (\w+) \{\n(.*?)^\}', src, re.S | re.M)
       for c, o in re.findall(r'^  (\w+) (?:"[^"]*"|\S+)(?: \[(.*)\])?$', b, re.M)}
FK = {(c, cc.strip('()').split(',')[0]): p for c, cc, p in re.findall(r'^Ref \w+: (\w+)\.(\(.*?\)|\w+) > (\w+)\.', src, re.M)}
rgb = lambda h: tuple(int(h[i:i+2], 16)/255 for i in (0, 2, 4))
P = V = G = U = S = M = rgb('222222')
X = dict(A=(1.5, 63), B=(98, 150), C=(185, 249), D=(284, 348), E=(383, 452)); R = 46
Y = lambda r: 12 + R*r
# table: (column, first row, last row, colour)
B = dict(person_types=('A', 0, 0, P), persons=('A', 1, 2, P), app_users=('A', 4, 4, P), audit_logs=('A', 6, 6, M),
         vehicles=('B', 2, 6, V), vehicle_types=('B', 7, 7, V),
         cards=('C', 1, 1, V), permits=('C', 2, 2, V), access_codes=('C', 3, 3, V), guest_passes=('C', 4, 4, U), blacklist=('C', 6, 6, U),
         parking_sessions=('D', 1, 5, S),
         access_policies=('E', 1, 1, G), gates=('E', 2, 2, G), gate_lanes=('E', 3, 3, G), gate_events=('E', 4, 4, S), alerts=('E', 5, 5, M))
# entity names of the conceptual model (Table 3 of the report)
NAME = {'person_types': 'PERSON_TYPE', 'persons': 'PERSON', 'app_users': 'APP_USER', 'audit_logs': 'AUDIT_LOG',
        'vehicles': 'VEHICLE', 'vehicle_types': 'VEHICLE_TYPE', 'cards': 'CARD', 'permits': 'PERMIT',
        'access_codes': 'ACCESS_CODE', 'guest_passes': 'GUEST_PASS', 'blacklist': 'BLACKLIST', 'parking_sessions': 'PARKING_SESSION',
        'access_policies': 'ACCESS_POLICY', 'gates': 'GATE', 'gate_lanes': 'GATE_LANE', 'gate_events': 'GATE_EVENT',
        'alerts': 'ALERT'}
def rect(t):
    c, a, b, _ = B[t]; x0, x1 = X[c]
    if t == 'vehicle_types': x0, x1 = x0-5, x1+5
    return mu.Rect(x0, Y(a)-11, x1, Y(b)+11)
# horizontal: (child, fk, row, dy, label); vertical: (child, fk)
H = [('cards', 'person_id', 1, 0, ''), ('vehicles', 'owner_person_id', 2, 0, 'owner'),
     ('permits', 'vehicle_id', 2, 0, ''), ('access_codes', 'vehicle_id', 3, 0, ''), ('guest_passes', 'vehicle_id', 4, 0, ''),
     ('parking_sessions', 'vehicle_id', 5, 0, ''), ('blacklist', 'vehicle_id', 6, 0, ''),
     ('parking_sessions', 'entry_card_id', 1, 0, 'entry'), ('parking_sessions', 'permit_id', 2, 0, ''),
     ('parking_sessions', 'entry_code_id', 3, -6, 'entry'), ('parking_sessions', 'exit_code_id', 3, 6, 'exit'),
     ('parking_sessions', 'guest_pass_id', 4, 0, ''),
     ('parking_sessions', 'policy_id', 1, 0, ''), ('parking_sessions', 'entry_lane_id', 3, -6, 'entry'),
     ('parking_sessions', 'exit_lane_id', 3, 6, 'exit'), ('gate_events', 'session_id', 4, 0, ''), ('alerts', 'session_id', 5, 0, '')]
Ve = [('persons', 'person_type_id'), ('app_users', 'person_id'), ('audit_logs', 'changed_by'), ('vehicles', 'vehicle_type_id'),
      ('access_policies', 'gate_id'), ('gate_lanes', 'gate_id'), ('gate_events', 'lane_id'), ('alerts', 'event_id')]
doc = mu.open(); pg = doc.new_page(width=453, height=Y(7)+13); LW = .9
for k in ('helv', 'hebo', 'heit'): pg.insert_font(fontname='x'+k, fontbuffer=mu.Font(k).buffer)   # embed the fonts
def end(p, d, kind, col):
    """symbol at box edge p; d = unit vector away from the box"""
    n = mu.Point(-d.y, d.x); L = lambda a, b: pg.draw_line(a, b, color=col, width=LW)
    if 'many' in kind:
        for s in (-1, 1): L(p + n*(3.4*s), p + d*7)
        c = p + d*9.1
    else:
        L(p+d*3-n*3.2, p+d*3+n*3.2); c = p + d*6
        if kind == 'one': L(p+d*5.4-n*3.2, p+d*5.4+n*3.2)
    if kind != 'one': pg.draw_circle(c, 2.1, color=col, fill=(1, 1, 1), width=LW)
def rel(ch, fk, a, b, lab=''):          # a = parent edge point, b = child edge point
    par = FK[ch, fk]; col = B[par][3]; d = (b-a)/abs(b-a); o = OPT[ch, fk]
    pg.draw_line(a, b, color=col, width=LW)
    end(a, d, 'one' if 'not null' in o else 'optone', col); end(b, d*-1, 'optone' if 'unique' in o else 'optmany', col)
    if lab:
        w = mu.get_text_length(lab, 'heit', 7); m = (a+b)/2
        pg.insert_text((m.x-w/2, m.y+(8.5 if lab == 'exit' else -4.5)), lab, fontname='xheit', fontsize=7, color=col)
for ch, fk, r, dy, lab in H:
    p, c = rect(FK[ch, fk]), rect(ch); y = Y(r)+dy
    a, b = (p.x1, c.x0) if p.x1 < c.x0 else (p.x0, c.x1)
    rel(ch, fk, mu.Point(a, y), mu.Point(b, y), lab)
for ch, fk in Ve:
    p, c = rect(FK[ch, fk]), rect(ch); x = (c.x0+c.x1)/2
    a, b = (p.y1, c.y0) if p.y1 < c.y0 else (p.y0, c.y1)
    rel(ch, fk, mu.Point(x, a), mu.Point(x, b))
for t, (*_, col) in B.items():
    r = rect(t); pg.draw_rect(r, color=col, width=1, fill=rgb('E3E3E3') if t == 'parking_sessions' else (1, 1, 1), radius=min(.2, 4/min(r.width, r.height)))
    ls = ['PARKING_', 'SESSION'] if t == 'parking_sessions' else [NAME[t]]
    for i, s in enumerate(ls):
        w = mu.get_text_length(s, 'hebo', 7.3); pg.insert_text((r.x0+(r.width-w)/2, (r.y0+r.y1)/2+3+(i-(len(ls)-1)/2)*10), s, fontname='xhebo', fontsize=7.3, color=col)
doc.subset_fonts(); doc.save(f'{out}/erd_overview.pdf')
shown = {(c, f) for c, f, *_ in H} | set(Ve)
print(len(B), 'tables', len(shown), 'shown; omitted:', [f'{c}.{f}->{p}' for (c, f), p in FK.items() if (c, f) not in shown], len(FK))
