"""Physical ERD as PNG: every table, column, type and foreign key, drawn from campusflow.dbml.
Tables stand in fixed columns (LAYOUT). Lines are horizontal / vertical only and are routed around
the tables; lines that start from the same primary key share a trunk, other lines only cross.
Usage (from docs/erd/figures): python3 erd_physical.py ../campusflow.dbml ../campusflow_physical_erd.png
Needs PyMuPDF, like the other two scripts: pip install pymupdf"""
import heapq, itertools, re, sys, pymupdf as mu
src = open(sys.argv[1], encoding='utf8').read()
T = {}
for name, body in re.findall(r'^Table (\w+) \{\n(.*?)^\}', src, re.S | re.M):
    body = re.split(r'^  (?:indexes|Note:)', body, flags=re.M)[0]
    T[name] = re.findall(r'^  (\w+) ("[^"]*"|\S+)(?: \[(.*)\])?$', body, re.M)
# a composite FK is drawn once, from its identifying (first) column
FK = list(dict.fromkeys((c, cc.strip('()').split(',')[0], p) for c, cc, p in
          re.findall(r'^Ref \w+: (\w+)\.(\(.*?\)|\w+) > (\w+)\.', src, re.M)))
OPT = {(t, c): (o or '').split(', ') for t, cols in T.items() for c, _, o in cols}
GROUP = {'#3498DB': '2F6DA8', '#27AE60': '2E8052', '#8E44AD': '75489A', '#E67E22': 'B5651D', '#C0392B': 'A83A32', '#7F8C8D': '5F6B6D'}
rgb = lambda h: tuple(int(h[i:i+2], 16)/255 for i in (0, 2, 4))
COLOR = {t: rgb(GROUP[k]) for k, ts in re.findall(r'^TableGroup \w+ \[color: (#\w+)\] \{\n(.*?)^\}', src, re.S | re.M) for t in ts.split()}

G = 10                                     # routing grid
RH, HH = 20, 30                            # row and header height (multiples of the grid)
# column of tables: x of its left edge, then (table, y of its top edge)
LAYOUT = [(40, [('person_types', 40), ('persons', 170), ('app_users', 390), ('audit_logs', 620)]),
          (390, [('vehicle_types', 40), ('vehicles', 170), ('cards', 430), ('blacklist', 640)]),
          (740, [('permits', 40), ('access_codes', 230), ('guest_passes', 510)]),
          (1100, [('gates', 40), ('parking_sessions', 230), ('alerts', 630)]),
          (1480, [('gate_lanes', 40), ('access_policies', 230), ('gate_events', 510)])]
W, H = 1810, 910
tl = lambda s, f='helv', z=11: mu.get_text_length(s, f, z)
def ty(t, c, ty_):
    ty_ = ty_.strip('"')
    return ('enum' if ty_.startswith('enum') else ty_) + ('' if 'pk' in OPT[t, c] or 'not null' in OPT[t, c] else ' NULL')
fk_cols = {(c, cc) for c, cc, _ in FK}
BOX, ROW = {}, {}
for x, ts in LAYOUT:
    w = max(34 + tl(c, 'hebo') + 22 + tl(ty(t, c, y)) + 8 for t, _ in ts for c, y, _ in T[t]); w = int(-(-w//G)*G)
    for t, y in ts:
        BOX[t] = (x, y, x+w, y+HH+RH*len(T[t]))
        for i, (c, *_r) in enumerate(T[t]): ROW[t, c] = y+HH+RH*i+RH//2
assert set(BOX) == set(T)

# ---- routing: A* on the grid, one net per parent table
NX, NY, M = W//G, H//G, 2                  # M = cells kept free around a table (room for the symbols)
blocked, port_row = set(), set()
for t, (x0, y0, x1, y1) in BOX.items():
    for i in range(x0//G-M, x1//G+M+1):
        for j in range(y0//G-1, y1//G+2):
            blocked.add((i, j))
def ports(t, c):
    x0, _, x1, _ = BOX[t]; j = ROW[t, c]//G
    return [((x0//G-M-1, j), (-1, 0), (x0//G, j)), ((x1//G+M+1, j), (1, 0), (x1//G, j))]     # free cell, outward direction, edge of the table
used = {}                                  # cell -> {net: set of directions of its line there}
nets, stubs, ends = {}, [], []
DIR = [(1, 0), (-1, 0), (0, 1), (0, -1)]
def ok(cell, din, dout, net):
    """may a line of this net pass the cell? foreign lines may only be crossed at a right angle"""
    for n, ds in used.get(cell, {}).items():
        if n != net and not (din == dout and all(d[0]*din[0]+d[1]*din[1] == 0 for d in ds) and len({abs(d[0]) for d in ds}) == 1): return False
    return True
tie = itertools.count()
def route(net, starts, goals):
    q, best, prev = [], {}, {}
    for cell, d, cost in starts:
        heapq.heappush(q, (cost, next(tie), cell, d)); best[cell, d] = cost
    while q:
        cost, _, cell, d = heapq.heappop(q)
        if best.get((cell, d), 1e9) < cost: continue
        for g, out, edge in goals:
            if cell == g and (d is None or d != out) and ok(cell, d or (-out[0], 0), (-out[0], 0), net):
                path = [cell]; k = (cell, d)
                while k in prev: k = prev[k]; path.append(k[0])
                return path[::-1], edge, out
        for nd in DIR:
            if d and nd == (-d[0], -d[1]): continue
            c2 = (cell[0]+nd[0], cell[1]+nd[1])
            if not (1 <= c2[0] < NX and 1 <= c2[1] < NY) or c2 in blocked: continue
            if d is not None and not ok(cell, d, nd, net): continue
            if any(n != net and any(abs(x[0]) == abs(nd[0]) for x in ds) for n, ds in used.get(c2, {}).items()): continue
            near = sum(1 for s in (-1, 1) for n, ds in used.get((c2[0]+s*nd[1], c2[1]+s*nd[0]), {}).items()
                       if n != net and any(abs(x[0]) == abs(nd[0]) for x in ds))
            cross = sum(1 for n in used.get(c2, {}) if n != net)
            nc = cost + 1 + (6 if d and nd != d else 0) + 5*cross + 1.2*near
            if nc < best.get((c2, nd), 1e9):
                best[c2, nd] = nc; prev[c2, nd] = (cell, d); heapq.heappush(q, (nc, next(tie), c2, nd))
    raise SystemExit(f'no route for {net}')
def mark(net, path):
    for a, b in zip(path, path[1:]):
        d = (b[0]-a[0], b[1]-a[1])
        for c in (a, b): used.setdefault(c, {}).setdefault(net, set()).add(d)
def dist(f): (a, b, *_), (c, d, *_) = BOX[f[2]], BOX[f[0]]; return abs(a-c)+abs(ROW[f[2], T[f[2]][0][0]]-ROW[f[0], f[1]])
for c, cc, p in sorted(FK, key=dist):
    tree = nets.setdefault(p, [])
    starts = [(cell, out, 0 if (cell, edge) in [(s[0], s[1]) for s in stubs] else 3) for cell, out, edge in ports(p, T[p][0][0])]
    starts += [(cell, None, 0) for path in tree for cell in path if len(used[cell]) == 1]
    path, edge, out = route(p, starts, ports(c, cc))
    for cell, o, e in ports(p, T[p][0][0]):                    # stub from the primary key to the first cell
        if path[0] == cell and (cell, e) not in [(s[0], s[1]) for s in stubs]: stubs.append((cell, e, o, p))
    tree.append(path); mark(p, path); ends.append((path[-1], edge, out, c, cc, p))
    used.setdefault(path[-1], {}).setdefault(p, set()).add((-out[0], 0))

# ---- drawing
doc = mu.open(); pg = doc.new_page(width=W, height=H)
for k in ('helv', 'hebo'): pg.insert_font(fontname='x'+k, fontbuffer=mu.Font(k).buffer)
pt = lambda c: mu.Point(c[0]*G, c[1]*G)
LW = 1.5
line = lambda a, b, col: pg.draw_line(a, b, color=col, width=LW, lineCap=1)
for p, tree in nets.items():
    arms = {}
    for path in tree:
        for a, b in zip(path, path[1:]):
            line(pt(a), pt(b), COLOR[p]); arms.setdefault(a, set()).add(b); arms.setdefault(b, set()).add(a)
    for cell, e, o, q in stubs:
        if q == p: arms.setdefault(cell, set()).add(e)
    for cell, _, out, *_r, q in ends:
        if q == p: arms.setdefault(cell, set()).add('end')
    for cell, a in arms.items():
        if len(a) > 2: pg.draw_circle(pt(cell), 3.2, color=COLOR[p], fill=COLOR[p])
def bar(x, y, col): line(mu.Point(x, y-6), mu.Point(x, y+6), col)
for cell, e, o, p in stubs:                                    # parent end: one
    line(pt(cell), pt(e), COLOR[p]); bar(e[0]*G+o[0]*8, e[1]*G, COLOR[p])
for cell, e, o, c, cc, p in ends:                              # child end: many, or at most one if UNIQUE
    col = COLOR[p]; a = pt(e); line(pt(cell), a, col)
    if 'unique' in OPT[c, cc]: bar(a.x+o[0]*8, a.y, col); bar(a.x+o[0]*12, a.y, col)
    else:
        for s in (-1, 1): line(mu.Point(a.x+o[0]*13, a.y), mu.Point(a.x, a.y+s*6), col)
text = lambda x, y, s, f='xhelv', z=11, col=(.13,)*3: pg.insert_text((x, y), s, fontname=f, fontsize=z, color=col)
for t, (x0, y0, x1, y1) in BOX.items():
    pg.draw_rect(mu.Rect(x0, y0, x1, y1), color=None, fill=(1, 1, 1))
    pg.draw_rect(mu.Rect(x0, y0, x1, y0+HH), color=None, fill=COLOR[t])
    text(x0+10, y0+20, t, 'xhebo', 13, (1, 1, 1))
    for i, (c, y, _) in enumerate(T[t]):
        b = y0+HH+RH*i; pk = 'pk' in OPT[t, c]
        if i % 2: pg.draw_rect(mu.Rect(x0, b, x1, b+RH), color=None, fill=(.965,)*3)
        text(x0+8, b+13.5, 'PK' if pk else 'FK' if (t, c) in fk_cols else '', 'xhebo', 8, (.5,)*3)
        text(x0+28, b+14, c, 'xhebo' if pk else 'xhelv')
        s = ty(t, c, y); text(x1-8-tl(s), b+14, s, col=(.42,)*3)
    pg.draw_rect(mu.Rect(x0, y0, x1, y1), color=COLOR[t], width=1.2)
x, y = 40, H-24; k = (.3,)*3                                   # legend
line(mu.Point(x, y), mu.Point(x+34, y), k); bar(x+8, y, k); text(x+42, y+4, 'one', col=k)
x += 95; line(mu.Point(x, y), mu.Point(x+34, y), k); [line(mu.Point(x+21, y), mu.Point(x+34, y+s*6), k) for s in (-1, 1)]; text(x+42, y+4, 'many', col=k)
x += 105; line(mu.Point(x, y), mu.Point(x+34, y), k); bar(x+22, y, k); bar(x+26, y, k); text(x+42, y+4, 'at most one (UNIQUE)', col=k)
x += 190; text(x, y+4, 'NULL = optional.  A dot joins lines that start from the same primary key; lines without a dot only cross.  Line colour = colour of the referenced table.', col=k)
pg.get_pixmap(dpi=150).save(sys.argv[2])
print(len(T), 'tables', len(ends), 'foreign keys')
