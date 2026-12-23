"""Physical ERD as PNG (every table, column, type and foreign key), drawn from campusflow.dbml.
Usage (from docs/erd/figures): python3 erd_physical.py ../campusflow.dbml ../campusflow_physical_erd.png
Needs Graphviz (the `dot` command): brew install graphviz / apt install graphviz"""
import html, re, subprocess, sys
src = open(sys.argv[1], encoding='utf8').read()
T = {}
for name, body in re.findall(r'^Table (\w+) \{\n(.*?)^\}', src, re.S | re.M):
    body = re.split(r'^  (?:indexes|Note:)', body, flags=re.M)[0]
    T[name] = re.findall(r'^  (\w+) ("[^"]*"|\S+)(?: \[(.*)\])?$', body, re.M)
# a composite FK is drawn once, from its identifying (first) column
FK = [(c, cc.strip('()').split(',')[0], p, pc.strip('()').split(',')[0]) for c, cc, p, pc in
      re.findall(r'^Ref \w+: (\w+)\.(\(.*?\)|\w+) > (\w+)\.(\(.*?\)|\w+)', src, re.M)]
FK = list(dict.fromkeys(FK))
fk_cols = {(c, cc) for c, cc, *_ in FK}
COLOR = {t: col for col, ts in re.findall(r'^TableGroup \w+ \[color: (#\w+)\] \{\n(.*?)^\}', src, re.S | re.M) for t in ts.split()}
esc = html.escape
out = ['digraph {', 'graph [rankdir=LR, nodesep=0.35, ranksep=1.5, bgcolor=white, fontname="Helvetica"]',
       'node [shape=plain, fontname="Helvetica", fontsize=11]',
       'edge [color="#555555", dir=both, arrowtail=tee, arrowsize=0.8, penwidth=1.1]']
for t, cols in T.items():
    rows = [f'<TR><TD COLSPAN="3" BGCOLOR="{COLOR[t]}"><FONT COLOR="white" POINT-SIZE="13"><B>{t}</B></FONT></TD></TR>']
    for i, (c, ty, o) in enumerate(cols):
        ty = ty.strip('"'); key = 'PK' if 'pk' in o.split(', ') else 'FK' if (t, c) in fk_cols else ''
        vals = re.findall(r"'(\w+)'", ty)
        if vals:                                          # long enums: three values per line
            ty = 'enum: ' + '<BR ALIGN="RIGHT"/>'.join(' | '.join(vals[k:k+3]) for k in range(0, len(vals), 3)) + '<BR ALIGN="RIGHT"/>'
        else:
            ty = esc(ty) + ('' if key == 'PK' or 'not null' in o else ' NULL')
        name = f'<B>{c}</B>' if key == 'PK' else c
        rows.append(f'<TR><TD PORT="{c}_l" ALIGN="LEFT"><FONT POINT-SIZE="8" COLOR="#777777">{key or " "}</FONT></TD>'
                    f'<TD ALIGN="LEFT">{name}</TD><TD PORT="{c}_r" ALIGN="RIGHT"><FONT COLOR="#666666">{ty}</FONT></TD></TR>')
    out.append(f'{t} [label=<<TABLE BORDER="1" COLOR="#888888" CELLBORDER="0" CELLSPACING="0" CELLPADDING="3">{"".join(rows)}</TABLE>>]')
OPT = {(t, c): o for t, cols in T.items() for c, _, o in cols}
for c, cc, p, pc in FK:                                   # crow's foot = many, single bar = at most one
    out.append(f'{p}:{pc}_r:e -> {c}:{cc}_l:w [arrowhead={"tee" if "unique" in OPT[c, cc].split(", ") else "crow"}]')
out.append('}')
subprocess.run(['dot', '-Tpng', '-Gdpi=130', '-o', sys.argv[2]], input='\n'.join(out).encode(), check=True)
print(len(T), 'tables', len(FK), 'foreign keys')
