#!/usr/bin/env bash
# Runs every test suite, each on a freshly rebuilt database (the suites must not share one:
# test_constraints.sql writes rows directly, bypassing the procedures).
# WARNING: drops and recreates the `campusflow` database.
#   bash sql/run_all_tests.sh            (MYSQL="mysql -u root -p" to be asked for a password)
set -euo pipefail
cd "$(dirname "$0")"
MYSQL=${MYSQL:-"mysql -u root"}

fresh() {
  $MYSQL < schema.sql
  $MYSQL < seed_minimal.sql
  $MYSQL campusflow < procedures.sql
}

echo "== 1/4 constraint tests (test_constraints.sql)"
fresh && python3 run_tests.py test_constraints.sql | tail -1

echo "== 2/4 DB-level concurrency tests (test_concurrency_db.py)"
fresh && python3 test_concurrency_db.py | grep -E "^T[0-9]"

echo "== 3/4 procedure tests (test_procedures.py)"
fresh && python3 test_procedures.py | grep -E "^(FAIL|ERROR)|passed"

echo "== 4/4 procedure concurrency tests (test_concurrency_procs.py)"
python3 test_concurrency_procs.py | grep -E "^FAIL|^[0-9]+ failed"
