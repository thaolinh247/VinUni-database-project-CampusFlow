"""Write the SQL of the appendices of main.tex: ddl_tables.sql (the CREATE TABLE statements of
sql/schema.sql) and ddl_views_indexes.sql (the views of sql/views.sql and the indexes of
sql/indexes.sql). Comments and column alignment are removed and long lines are broken between
words, so that the text fits a two-column page and still runs. Run from docs/paper after every
change to one of these files: python3 make_ddl.py"""
import re

WIDTH = 49


def wrap(line):
    """Break a long line after a space or comma that is outside quotes."""
    indent = re.match(r' *', line).group()[:8]
    text = re.sub(r' {2,}', ' ', line.strip())
    out = []
    while len(indent + text) > WIDTH:
        quoted, cut = False, None
        for i, ch in enumerate(text):
            if ch == "'":
                quoted = not quoted
            elif ch in ' ,' and not quoted and i > 0:
                if cut is not None and len(indent) + i + 1 > WIDTH:
                    break
                cut = i + 1
        if cut is None or cut >= len(text):
            break
        out.append(indent + text[:cut].rstrip())
        if len(out) == 1:
            indent += '  '
        text = text[cut:].lstrip()
    return out + [indent + text]


def statements(path, start):
    s = re.sub(r'[ \t]*--.*', '', open(path, encoding='utf8').read())
    found = re.findall(rf'^{start}.*?;[ \t]*$', s, re.S | re.M)
    return ['\n'.join(x for line in t.split('\n') if line.strip() for x in wrap(line)) for t in found]


tables = statements('../../sql/schema.sql', 'CREATE TABLE')
views = statements('../../sql/views.sql', 'CREATE VIEW')
indexes = statements('../../sql/indexes.sql', 'CREATE INDEX')
open('ddl_tables.sql', 'w', encoding='utf8').write('\n\n'.join(tables) + '\n')
open('ddl_views_indexes.sql', 'w', encoding='utf8').write('\n\n'.join(views) + '\n\n' + '\n'.join(indexes) + '\n')
print(len(tables), 'tables,', len(views), 'views,', len(indexes), 'indexes')
