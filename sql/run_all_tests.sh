#!/usr/bin/env bash
# Runs every test suite and stops at the first one that fails: every suite exits with a code
# other than 0 when a check fails, and pipefail passes it through the filters below. Suites 1, 2, 3 and 13 start from a freshly rebuilt database
# (test_constraints.sql writes rows directly, bypassing the procedures); suites 3-12 share one.
# Load order: schema -> seed -> parking-policy tables -> procedures -> jobs -> triggers -> views
# -> parking_policy_phase_b -> roles.
# Reloading procedures.sql or views.sql drops their routines / views and the grants on them,
# so roles.sql must always run after them (fresh() does).
# WARNING: drops and recreates the `campusflow` database, and replaces the cf_* MySQL accounts
# (test_permissions.py, test_web.py), then creates them again with the passwords in .env — run it on a
# development server only.
#   bash sql/run_all_tests.sh
# Connection settings come from app/config.py (environment or .env): CF_DB_HOST / CF_DB_PORT or
# CF_DB_SOCKET (auto-detected on Linux and macOS), CF_SETUP_USER / CF_SETUP_PASSWORD. The mysql
# client gets the same settings; the password goes through MYSQL_PWD, not the command line.
# Set MYSQL yourself to override, e.g. MYSQL="mysql -u root -p".
set -euo pipefail
cd "$(dirname "$0")"
if [ -z "${MYSQL:-}" ]; then
  MYSQL="mysql $(python3 ../app/config.py mysql-args)"
  CF_PW=$(python3 -c "import sys; sys.path.insert(0, '../app'); import config; print(config.setup_credentials()[1])")
  [ -n "$CF_PW" ] && export MYSQL_PWD="$CF_PW"
fi
export CF_TEST_ACCOUNTS=recreate

# An incomplete set of account passwords would only stop the run after suite 10, after the old
# accounts are gone. Check it before anything is changed; no password at all is fine.
python3 - <<'PY'
import os, sys
sys.path.insert(0, '../app')
import config
from create_accounts import passwords_from_env
config.load_dotenv()
if any(k.startswith('CF_DB_PASSWORD_') and v for k, v in os.environ.items()):
    passwords_from_env()
PY

# Call fresh on a line of its own: inside `fresh && cmd` Bash ignores set -e in the function,
# so a failed load would go unnoticed and the tests would run on a half-built database.
fresh() {
  $MYSQL < schema.sql
  $MYSQL < seed_minimal.sql
  python3 apply_parking_policy.py apply > /dev/null   # columns that procedures.sql needs
  $MYSQL campusflow < procedures.sql
  $MYSQL campusflow < jobs.sql           # not events.sql: the tests call the jobs themselves
  $MYSQL campusflow < triggers.sql
  $MYSQL campusflow < views.sql
  $MYSQL campusflow < parking_policy_phase_b.sql
  $MYSQL campusflow < roles.sql
}
# test_permissions.py and test_web.py drop the cf_* accounts when they end. Create them again from .env, so that
# the simulator below and the web app can still log in. Nothing to do if .env has no passwords
# (the simulator then uses the setup account); an incomplete set stops the run with a message.
restore_accounts() {
  if python3 -c "import os, sys; sys.path.insert(0, '../app'); import config; config.load_dotenv()
sys.exit(not any(k.startswith('CF_DB_PASSWORD_') and v for k, v in os.environ.items()))"; then
    python3 create_accounts.py --replace
  else
    echo "no CF_DB_PASSWORD_* set: cf_* accounts not created"
  fi
}
summary() { grep -E "^(FAIL|ERROR)|^[0-9]+ passed"; }

echo "== offline checks: policy migration runner, setup guard"
python3 test_parking_policy_runner.py 2>&1 | tail -1
python3 test_setup_safety.py 2>&1 | tail -1

echo "== 1/13 constraint tests (test_constraints.sql)"
fresh
python3 run_tests.py test_constraints.sql | grep -E "^FAIL"

echo "== 2/13 DB-level concurrency tests (test_concurrency_db.py)"
fresh
python3 test_concurrency_db.py | grep -E "^T[0-9]"

echo "== 3/13 procedure tests (test_procedures.py)"
fresh
python3 test_procedures.py | summary

echo "== 4/13 procedure concurrency tests (test_concurrency_procs.py)"
python3 test_concurrency_procs.py | grep -E "^FAIL|^[0-9]+ failed"

echo "== 5/13 triggers: append-only, audit, locked columns (test_audit.py)"
python3 test_audit.py | summary

echo "== 6/13 admin and parking-policy procedures (test_admin_procs.py, test_parking_policy.py)"
python3 test_admin_procs.py | summary
python3 test_parking_policy.py | summary

echo "== 7/13 caller must match @app_user_id (test_actor_match.py)"
python3 test_actor_match.py | summary

echo "== 8/13 owner sees only own data (test_owner_isolation.py)"
python3 test_owner_isolation.py | summary

echo "== 9/13 least privilege with the real accounts, login lookup (test_permissions.py)"
accounts=0
python3 test_permissions.py | summary || accounts=$?

echo "== 10/13 web app: guard pages, login, roles, CSRF, XSS (../app/test_web.py)"
python3 ../app/test_web.py | summary || accounts=$?
restore_accounts                       # suites 9 and 10 replace the accounts; also when one failed
[ "$accounts" -eq 0 ] || exit "$accounts"

echo "== 11/13 pooled connections do not leak user / transaction, retry after a lock error (../app/test_connection_reuse.py)"
python3 ../app/test_connection_reuse.py | summary

echo "== 12/13 crypto: HMAC, AES-GCM, keys, normalization (../app/test_crypto.py)"
python3 ../app/test_crypto.py | summary

echo "== 13/13 gate simulator smoke run (../sim/gate_simulator.py)"
fresh
python3 ../sim/gate_simulator.py --vehicles 60 --guests 15 --requests 1500 --threads 8 \
  --seed 7 --ephemeral-keys | grep -E "gate calls|PASS|FAIL"

echo "All suites passed. The database was rebuilt and the demo data is gone. Before a demo, run:"
echo "  python3 setup_demo.py --reset    (deletes all campusflow data and loads the demo data again)"
