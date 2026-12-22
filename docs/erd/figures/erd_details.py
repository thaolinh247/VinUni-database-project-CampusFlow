"""Detail ERD figures: hand-made layout, straight lines only. Columns, types and cardinalities come
from campusflow.dbml; every foreign key is checked to appear.
Usage (from docs/erd/figures): python3 erd_details.py ../campusflow.dbml .   (needs PyMuPDF: pip install pymupdf)"""
import re, sys, pymupdf as mu
src = open(sys.argv[1], encoding='utf8').read(); out = sys.argv[2]
T = {}
for n, b in re.findall(r'^Table (\w+) \{\n(.*?)^\}', src, re.S | re.M):
    b = re.split(r'^  (?:indexes|Note:)', b, flags=re.M)[0]
    T[n] = [(c, 'enum' if 'enum' in ty else ty, o) for c, ty, o in re.findall(r'^  (\w+) ("[^"]*"|\S+)(?: \[(.*)\])?$', b, re.M)]
FK = {(c, cc.strip('()').split(',')[0]): p for n, c, cc, p in
      re.findall(r'^Ref (\w+): (\w+)\.(\(.*?\)|\w+) > (\w+)\.', src, re.M) if n != 'fk_alerts_event_session'}
INK, GREY, HEAD = (.13,)*3, (.35,)*3, (.89,)*3
RH, HH, FS, KW, GAP, W = 11, 13, 8, 15, 24, 453
tl = lambda s, f='helv', z=FS: mu.get_text_length(s, f, z)
drawn = set()
ty = lambda t: [y + ('' if 'not null' in o or 'pk' in o else '?') for _, y, o in T[t]]
width = lambda t: KW + 9 + max(tl(c, 'hebo' if 'pk' in o else 'helv') + tl(y) for (c, _, o), y in zip(T[t], ty(t)))
FKH = 11                                # height of foreign-key rows (taller where stubs sit side by side)
rows = lambda t: [FKH if (t, r[0]) in FK else RH for r in T[t]]
height = lambda t: HH + sum(rows(t)) + 2
def off(t, c):
    """distance from the top of a table to the middle of a row"""
    i = [r[0] for r in T[t]].index(c); h = rows(t); return HH + sum(h[:i]) + h[i]/2
swidth = lambda n: tl(n) + 8

class Fig:
    def __init__(s, h):
        s.d = mu.open(); s.p = s.d.new_page(width=W, height=h); s.box = {}
        for k in ('helv', 'hebo', 'heit'): s.p.insert_font(fontname='x'+k, fontbuffer=mu.Font(k).buffer)   # embed the fonts
    def table(s, t, x, y):
        s.box[t] = mu.Rect(x, y, x+width(t), y+height(t)); return s.box[t]
    def row(s, t, c): return s.box[t].y0 + off(t, c)
    def stub(s, name, x, y0, y1=None):
        """dashed box for a table drawn in another figure"""
        r = mu.Rect(x, y0-4.9, x+swidth(name), (y1 or y0)+4.9); q = s.p
        q.draw_rect(r, color=INK, width=.7, dashes='[2.5 1.8] 0', radius=min(.3, 2.5/min(r.width, r.height)))
        q.insert_text((x+4, (r.y0+r.y1)/2+2.7), name, fontname='xhelv', fontsize=FS, color=INK); return r
    def end(s, p, d, kind):
        n = mu.Point(-d.y, d.x); L = lambda a, b: s.p.draw_line(a, b, color=INK, width=.8)
        if kind == 'many':
            for k in (-1, 1): L(p+n*(3.2*k), p+d*6)
            c = p+d*7.9
        else:
            L(p+d*2.6-n*2.8, p+d*2.6+n*2.8); c = p+d*5.2
            if kind == 'one': L(p+d*4.8-n*2.8, p+d*4.8+n*2.8)
        if kind != 'one': s.p.draw_circle(c, 1.9, color=INK, fill=(1, 1, 1), width=.8)
    def rel(s, c, col, a, b):
        """a = point on the parent, b = point on the child"""
        assert abs(a.x-b.x) < .01 or abs(a.y-b.y) < .01, (c, col, a, b)
        o = next(o for n, _, o in T[c] if n == col); d = (b-a)/abs(b-a)
        s.p.draw_line(a, b, color=INK, width=.8)
        s.end(a, d, 'one' if 'not null' in o else 'optone'); s.end(b, d*-1, 'optone' if 'unique' in o else 'many'); drawn.add((c, col))
    def link(s, c, col, side, x=None, rect=None):
        """horizontal relation from a FK row to a table, or to a stub that is created here"""
        y = s.row(c, col); p = FK[c, col]; b = s.box[c]; bx = b.x0 if side == 'L' else b.x1
        r = rect or s.box.get(p)
        if r is None: r = s.stub(p, bx-GAP-swidth(p) if side == 'L' else bx+GAP, y)
        s.rel(c, col, mu.Point(r.x1 if side == 'L' else r.x0, y), mu.Point(bx, y))
    def vert(s, c, col, x):
        a, b = s.box[FK[c, col]], s.box[c]; s.rel(c, col, mu.Point(x, a.y1), mu.Point(x, b.y0))
        s.p.insert_text((x+6, (a.y1+b.y0)/2+2.5), col, fontname='xheit', fontsize=7, color=INK)
    def save(s, name):
        for t, r in s.box.items():
            q = s.p; q.draw_rect(mu.Rect(r.x0, r.y0, r.x1, r.y0+HH), color=HEAD, fill=HEAD, width=0)
            q.insert_text(((r.x0+r.x1-tl(t, 'hebo', 8.5))/2, r.y0+9.4), t, fontname='xhebo', fontsize=8.5, color=INK)
            q.draw_line((r.x0, r.y0+HH), (r.x1, r.y0+HH), color=INK, width=.7)
            for i, ((c, _, o), y) in enumerate(zip(T[t], ty(t))):
                b = r.y0+off(t, c)+2.8; pk = 'pk' in o; k = 'PK' if pk else 'FK' if (t, c) in FK else ''
                q.insert_text((r.x0+3, b), k, fontname='xhebo', fontsize=6, color=GREY)
                q.insert_text((r.x0+KW, b), c, fontname='xhebo' if pk else 'xhelv', fontsize=FS, color=INK)
                q.insert_text((r.x1-3-tl(y), b), y, fontname='xhelv', fontsize=FS, color=GREY)
            q.draw_rect(r, color=INK, width=.9)
            assert r.x0 >= 0 and r.x1 <= W and r.y1 <= q.rect.height, (name, t, r)
        s.d.subset_fonts(); s.d.save(f'{out}/{name}.pdf')
        print(name, 'height %.1f cm' % (s.p.rect.height/28.35), 'free right %.0f' % (W-max(r.x1 for r in s.box.values())))

# people and vehicles: persons in the middle, everything else around it
f = Fig(1+height('person_types')+27+height('persons')+27+height('vehicles')+1)
x = (W-width('cards')-width('persons')-width('app_users')-60)/2
xp = x+width('cards')+30; mid = xp+width('persons')/2; y = 1
f.table('person_types', mid-width('person_types')/2, y); y += height('person_types')+27
f.table('persons', xp, y); yp = y; y += height('persons')+27
f.table('vehicles', mid-width('vehicles')/2, y)
f.table('cards', x, yp); f.table('app_users', xp+width('persons')+30, yp)
f.table('vehicle_types', f.box['vehicles'].x0-30-width('vehicle_types'), y+RH)
f.vert('persons', 'person_type_id', mid); f.vert('vehicles', 'owner_person_id', mid)
f.link('app_users', 'person_id', 'L')
f.link('cards', 'person_id', 'R'); f.link('vehicles', 'vehicle_type_id', 'L')
f.save('erd_people_vehicles')

FKH = 16
# credentials: one tall "vehicles" stub in the middle
h = height('permits')+12+height('access_codes'); f = Fig(h+2)
xs = 1+swidth('person_types')+GAP; wl = width('guest_passes')
f.table('blacklist', xs+wl-width('blacklist'), 1); f.table('guest_passes', xs, h-height('guest_passes')+1)
xm = xs+wl+GAP; xr = xm+swidth('vehicles')+GAP
f.table('permits', xr, 1); f.table('access_codes', xr, 1+height('permits')+12)
v = f.stub('vehicles', xm, 14, h-10)
for t, sd in (('blacklist', 'R'), ('guest_passes', 'R'), ('permits', 'L'), ('access_codes', 'L')): f.link(t, 'vehicle_id', sd, rect=v)
f.link('guest_passes', 'person_type_id', 'L'); f.link('guest_passes', 'issued_by', 'L')
f.save('erd_credentials')

# gates and policies (top), parking session (bottom)
hp = height('access_policies'); f = Fig(hp+16+height('parking_sessions')+2); g = 24
x = 1; x += width('gate_lanes')+g
yg = 1+off('access_policies', 'gate_id')-off('gates', 'gate_id')
f.table('access_policies', x+width('gates')+g, 1); f.table('gates', x, yg)
# lanes lowered so that its gate_id row meets the gates table
f.table('gate_lanes', 1, yg+off('gates', 'gate_id')-off('gate_lanes', 'gate_id'))
f.link('gate_lanes', 'gate_id', 'R'); f.link('access_policies', 'gate_id', 'L')
f.link('access_policies', 'person_type_id', 'R'); f.link('access_policies', 'vehicle_type_id', 'R')
xs = (W-width('parking_sessions'))/2; b = f.table('parking_sessions', xs, hp+17)
for c in ('vehicle_id', 'permit_id', 'guest_pass_id', 'entry_card_id'): f.link('parking_sessions', c, 'L')
def pair(t, c1, c2, side):
    p = FK[t, c1]; b = f.box[t]; r = f.stub(p, b.x0-GAP-swidth(p) if side == 'L' else b.x1+GAP, f.row(t, c1), f.row(t, c2))
    f.link(t, c1, side, rect=r); f.link(t, c2, side, rect=r)
pair('parking_sessions', 'entry_code_id', 'exit_code_id', 'L'); pair('parking_sessions', 'entry_lane_id', 'exit_lane_id', 'R')
r = f.stub('access_policies', b.x1+GAP, f.row('parking_sessions', 'policy_id')); f.link('parking_sessions', 'policy_id', 'R', rect=r)
f.link('parking_sessions', 'applied_person_type_id', 'R')
f.save('erd_gates_sessions')

# gate events, alerts, audit log
dy = off('alerts', 'event_id')-off('gate_events', 'event_id')
f = Fig(max(height('gate_events')+dy, height('alerts')+12+height('audit_logs'))+2); g = 20; GAP = 19
xs = 1+swidth('parking_sessions')+GAP
f.table('gate_events', xs, 1+dy); xa = xs+width('gate_events')+GAP+1
f.table('alerts', xa, 1); f.table('audit_logs', xa, 1+height('alerts')+12)
f.link('alerts', 'event_id', 'L')
f.link('alerts', 'session_id', 'R'); f.link('alerts', 'resolved_by', 'R'); f.link('audit_logs', 'changed_by', 'R')
for c in ('lane_id', 'vehicle_id', 'session_id', 'card_id', 'guest_pass_id', 'guard_user_id'): f.link('gate_events', c, 'L')
pair('gate_events', 'code_id', 'presented_code_id', 'L')
print('right edge', xa+width('alerts')+GAP+swidth('parking_sessions'))
f.save('erd_monitoring')
print('missing FKs:', set(FK)-drawn, len(drawn))
