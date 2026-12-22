"""Write ddl_tables.sql (Appendix B of main.tex): the CREATE TABLE statements of sql/schema.sql
without comments. Run from docs/paper after every change to schema.sql: python3 make_ddl.py"""
import re
s = open('../../sql/schema.sql', encoding='utf8').read()
s = re.sub(r'[ \t]*--.*', '', s)
tables = [re.sub(r'\n\s*\n+', '\n', t) for t in re.findall(r'^CREATE TABLE.*?;[ \t]*$', s, re.S | re.M)]
open('ddl_tables.sql', 'w', encoding='utf8').write('\n\n'.join(tables) + '\n')
print(len(tables), 'tables')
