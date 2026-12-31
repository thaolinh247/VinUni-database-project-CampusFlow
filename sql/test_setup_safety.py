import importlib.util
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('setup_demo', ROOT / 'setup_demo.py')
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class Cursor:
    def __init__(self, rows=(), error=None): self.rows, self.error = rows, error
    def execute(self, *_):
        if self.error: raise self.error
    def fetchall(self): return self.rows
    def close(self): pass


class Conn:
    def __init__(self, rows=(), error=None): self.c = Cursor(rows, error)
    def cursor(self): return self.c


class SetupGuardTests(unittest.TestCase):
    def test_empty_passes(self): setup.preflight_managed_objects(Conn(), 'localhost')
    def test_application_account_fails(self):
        with self.assertRaises(SystemExit): setup.preflight_managed_objects(Conn([('cf_admin','localhost')]), 'localhost')
    def test_definer_fails(self):
        with self.assertRaises(SystemExit): setup.preflight_managed_objects(Conn([('cf_definer','localhost')]), 'localhost')
    def test_role_fails(self):
        with self.assertRaises(SystemExit): setup.preflight_managed_objects(Conn([('r_guard','')]), 'localhost')
    def test_denied_fails_closed(self):
        with self.assertRaises(SystemExit): setup.preflight_managed_objects(Conn(error=PermissionError()), 'localhost')
    def test_inconclusive_fails_closed(self):
        conn = Conn(); conn.c.rows = None
        with self.assertRaises(SystemExit): setup.preflight_managed_objects(conn, 'localhost')

    def test_executable_setup_stage_order(self):
        tree = ast.parse((ROOT / 'setup_demo.py').read_text(encoding='utf-8'))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        calls = []
        for node in ast.walk(main):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id not in {'sql', 'script'} or not node.args or not isinstance(node.args[0], ast.Constant):
                continue
            calls.append((node.lineno, node.func.id, node.args[0].value))
        calls.sort()
        stages = [(kind, name) for _, kind, name in calls]
        expected = [
            ('sql', 'schema.sql'), ('sql', 'seed_minimal.sql'),
            ('script', 'sql/apply_parking_policy.py'), ('sql', 'procedures.sql'),
            ('sql', 'triggers.sql'), ('sql', 'jobs.sql'), ('sql', 'views.sql'),
            ('sql', 'parking_policy_phase_b.sql'), ('sql', 'roles.sql'),
            ('script', 'sql/create_accounts.py'), ('script', 'sim/generate_history.py'),
            ('script', 'sql/seed_demo.py'), ('sql', 'indexes.sql'),
            ('sql', 'events.sql'), ('sql', 'parking_policy_events.sql'),
        ]
        self.assertEqual(stages, expected)
        self.assertNotIn(('sql', 'parking_policy.sql'), stages)
        names = [name for _, name in stages]
        self.assertLess(names.index('sql/apply_parking_policy.py'), names.index('procedures.sql'))
        self.assertLess(names.index('procedures.sql'), names.index('parking_policy_phase_b.sql'))
        self.assertLess(names.index('triggers.sql'), names.index('parking_policy_phase_b.sql'))
        self.assertLess(names.index('parking_policy_phase_b.sql'), names.index('roles.sql'))
        self.assertLess(names.index('roles.sql'), names.index('sql/create_accounts.py'))
        self.assertLess(names.index('sql/seed_demo.py'), names.index('indexes.sql'))
        self.assertLess(names.index('indexes.sql'), names.index('events.sql'))
        self.assertLess(names.index('events.sql'), names.index('parking_policy_events.sql'))


if __name__ == '__main__': unittest.main()
