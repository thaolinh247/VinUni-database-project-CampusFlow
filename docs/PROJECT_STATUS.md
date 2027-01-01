# CampusFlow — project status (Dec 29, 2026)

COMP3030 final project. One MySQL database shared by every campus gate: access control
lives in the data, so a vehicle can leave through any gate and the database itself
guarantees one open session per vehicle, even when gates race.

Sections 1 and 6 give the state on Dec 29: what exists and what is still open. Sections 2, 3
and 5 describe the security and testing work of Dec 20-23 (branch `feature/security-testing`).

---

## 1. What exists now

| Layer | Files | State |
|---|---|---|
| Schema (ERD v3.3 + parking-policy extension) | `sql/schema.sql`, `sql/parking_policy.sql`, `sql/seed_minimal.sql` | core schema remains 17 tables; additive parking-policy tables preserve existing rows and audit history (`docs/parking_policy.md`) |
| Gate and business procedures | `sql/procedures.sql` | done; entry / exit, overrides, access codes, guest passes, permits (issue, suspend / revoke), vehicle registration and sale, bans, alerts |
| Security triggers | `sql/triggers.sql` | done; append-only logs, audit, locked columns, system actor |
| Read paths | `sql/views.sql` | done; guard and analyst views, owner procedures, login lookup |
| Roles and grants | `sql/roles.sql`, `sql/create_accounts.py` | done; five least-privilege roles and login accounts |
| Application layer | `app/config.py`, `app/crypto.py`, `app/db.py` | done; connection settings, HMAC / AES-GCM, pooled connections per role |
| Gate simulator | `sim/gate_simulator.py` | done; multi-threaded gate traffic through the real procedures |
| Tests | `sql/run_all_tests.sh` (13 suites + a simulator run) | 294 automated checks on the database + 14 offline checks of the setup scripts, all passing on MySQL 8.4.2, 8.0.46 and 9.5.0 |
| Web app (Flask) | `app/web.py`, `app/templates/` | includes parking policy notice/map, guard long-stay registration, area assignment, owner notices and improper-parking reports, admin vehicle classification and relocation records |
| Scheduled events (FR13 + parking policy) | `sql/jobs.sql`, `sql/events.sql`, `sql/parking_policy.sql` | existing alerts and cleanup plus an idempotent per-period unregistered-overstay ledger |
| Reports (FR12, FR14, FR15) | `sql/reports_traffic.sql`, `sql/check_reports.sql`, `sim/check_reports.py` | done; 13 report statements match totals recomputed from the base tables at 100k gate events |
| Indexes / benchmark | `sql/indexes.sql`, `sim/generate_history.py`, `sim/benchmark.py`, `docs/benchmark/` | done; the first four indexes measured before and after at 10k and 100k gate events, the fifth (`audit_logs`, lane direction history) in `lane_direction_index_mysql84.txt`; the `*_mysql84.txt` files are on MySQL 8.4.2 (used in the design document), the others on 26.7.0 |
| Gate latency | `sim/gate_simulator.py`, `docs/benchmark/gate_latency_mysql84.txt` | measured with 1 to 32 concurrent clients on MySQL 8.4.2 |

---

## 2. Security design in one page

**Accounts.** One MySQL account per web role, each with exactly one role from `roles.sql`.
Passwords come from `.env` (never the repository).

| Account | Can | Cannot |
|---|---|---|
| `cf_guard` | gate procedures, guest passes, resolve alerts, `v_guard_*` views (masked plates) | read any table |
| `cf_owner` | own access codes; own vehicles / history / codes through procedures | read any table or view |
| `cf_admin` | admin procedures; insert reference data; update only allowed columns; read all tables except password hashes | write vehicles, permits, sessions, codes or logs directly; delete (except unused policies) |
| `cf_analyst` | `v_an_*` views (no person or vehicle identifiers) | anything else |
| `cf_auth` | `sp_auth_lookup` (login) | anything else |

**Who is acting.** The backend runs `SET @app_user_id = <logged-in user>` on every request
(`app/db.request_connection` does it and clears it afterwards, even on errors).
Procedures run as `cf_definer`, a locked account with only the table rights they need
(`procedures.sql`, test G3); views and triggers are still defined by root.
Every procedure with a user parameter refuses a caller other than `@app_user_id`;
audit triggers refuse application writes without it. Changes made outside the app
(root maintenance, scheduled events) are recorded as the **system actor**, user 0,
which cannot log in and cannot be edited.

**Audit.** `gate_events` and `audit_logs` are append-only. Every admin change to persons,
accounts, cards, gates, lanes, policies, bans and type lists writes one `audit_logs` row
with the admin's id; vehicles and permits are audited by their procedures. Password
hashes, phone ciphertext and card UIDs never enter the audit JSON.

**Rules the DDL could not express, now enforced by triggers.** Persons are never
VISITOR / DELIVERY; a card keeps its holder; a lane keeps its gate while its direction can
be changed with an audit record; historical event reports resolve direction from that
append-only audit history; person
type names never change; a ban can only be shortened, and is removed only through
`sp_lift_blacklist` (deleted if it has not started, ended at "now" if it has).

**Crypto (`app/crypto.py`).** Plates, card UIDs and access codes are looked up by
HMAC-SHA256 with one key per purpose; plates and phone numbers are stored encrypted with
AES-256-GCM (`version | key_id | nonce | ciphertext | tag`, column name authenticated);
guards see masked plates (`30A-***45`). Missing or reused keys stop the app at start-up.

---

## 3. Changes on this branch

**New procedures** — `sp_register_vehicle`, `sp_set_permit_status`, `sp_lift_blacklist`,
`sp_resolve_alert` (FR10 had no way to add an owned vehicle or suspend a permit);
`sp_owner_vehicles`, `sp_owner_history`, `sp_owner_codes`, `sp_auth_lookup`.

**Bugs fixed in the gate procedures**

| Bug | Effect before | Fix |
|---|---|---|
| A second EXIT code locked in the same visit hit `UNIQUE(dedupe_session_id, alert_type)` | the 5th failed scan errored and rolled back, so the code was never locked (unlimited guesses) and the scan was not logged | `CODE_LOCKED` may repeat per session (`schema.sql`); still one alert per code |
| Same `request_id` reused for a different request | the old answer was replayed: a different vehicle got `ACCEPTED` (barrier opens) without a session | `gate_events.request_fingerprint`; a mismatch returns `REJECTED / REQUEST_CONFLICT` and writes nothing |
| `sp_register_vehicle` locked through the `active_plate` index, in the opposite order to a sale | deadlock (error 1213) when a sale and a registration of the same plate raced; data stayed correct | the vehicle row is locked first, by primary key, with `sp_lock_vehicle_by_plate` (test C14) |

**Schema changes** (`schema.sql`; rebuild your database):
- new column `gate_events.request_fingerprint BINARY(32) NULL`
- `alerts.dedupe_session_id` now excludes `CODE_LOCKED` as well as `MANUAL_OVERRIDE`

**Edits to existing files owned by others** (please review):
- `procedures.sql`: `@app_user_id` check in every procedure with a user parameter; the two gate fixes; four new procedures at the end
- `proc_testlib.py`: `call()` sets and clears `@app_user_id` like the backend; connection settings from `app/config.py`
- `test_procedures.py`: R5b now expects a VISITOR person to be refused by the trigger; new P6b, R9d
- `test_concurrency_procs.py`: new C13, C14
- `run_tests.py`, `test_concurrency_db.py`, `schema_doc.py`, `to_dbml.py`: no hard-coded socket

**Portability.** All scripts read connection settings from `app/config.py`
(environment or `.env`; socket auto-detected on Linux and macOS, otherwise TCP).
The database name is fixed: `campusflow`.

---

**Design-review fixes (Dec 23)**

| Problem | Fix |
|---|---|
| `run_tests.py` and `test_concurrency_db.py` ended with exit code 0 even when a check failed | both exit with 1; `run_all_tests.sh` stops at the first failing suite |
| A negative test passed on any MySQL error | each names its error number and constraint / column / trigger message (`EXPECT FAIL 1062 uq_...`) |
| An admin edit of an unused policy could overlap its first use: the session kept 30 minutes, the policy said 60 | the policy is read `FOR SHARE` in `sp_gate_entry_core` (test C15, new invariant) |
| A guard override could be replayed without a valid actor | the caller is checked before the idempotency lookup (M6) |
| An INACTIVE owner's vehicle could still enter by QR code or override | rejected with `OWNER_INACTIVE`; exit unchanged (R23b) |
| An exit that arrived before the entry committed failed with error 3819 | exit time is never earlier than entry time (X2) |
| A sale revoked permits without auditing them | one `audit_logs` row per permit (P5) |
| Overstay was detected up to 59 s late | the views compare timestamps, not whole minutes (X3) |
| The simulator ignored every guest-pass error | only "already on campus" is expected; anything else fails the run |

**Second review (Dec 23)**

| Problem | Fix |
|---|---|
| An EXIT code could be issued although the permit used at entry was revoked, so the gate refused it at once | `sp_create_access_code` checks that permit too (R31) |
| The docs said MySQL fixes `NOW()` when a CALL starts; inside a procedure it moves with every statement | wording fixed; the code was right (it reads `NOW(3)` once, before the lock) |
| An exit that waited for its entry was logged at the entry time, not the request time | only `exit_time` / `used_at` / `revoked_at` are raised; `event_time` keeps the request time (X2, C17) |
| An EXIT code could be older than its session and be refused with CREDENTIAL_MISMATCH | `created_at` is raised to the entry time (X4) |
| A code revoked after it expired was reported as CODE_REVOKED | CODE_EXPIRED (R32) |
| Two guards with the same new plate: one got a raw `Duplicate entry`, and the simulator run failed now and then | `sp_issue_guest_pass` retries on the winner's row (C16) |
| `run_all_tests.sh` left the `cf_*` accounts dropped, so with a filled `.env` suite 12 and the simulator failed with `Access denied` | the script creates them again from `.env` after suite 9 |
| `sp_owner_codes` showed REVOKED for a code the gate reports as CODE_EXPIRED | same rule in both places (R32) |
| The simulator compared only ACCEPTED / REJECTED on a replay | it compares result, reject reason and session id, and prints where every iteration went |

**Simplification (Dec 23, schema v3.3)**

- Removed the lock-out after 5 failed code scans (`access_codes.failed_attempts`, `sp_code_failed_scan`, the `CODE_LOCKED` alert and reject reason, test C10). A 128-bit token cannot be guessed, and the lock-out let anyone disable a valid code. The first row of "Bugs fixed" above concerns the removed code.
- Removed `gate_events.presented_code_id`: a code of another vehicle is still rejected and logged as `CODE_MISMATCH`.
- `sp_owner_codes` no longer returns `failed_attempts`.

**The tables changed: rebuild the database** (section 4, all SQL files in order); reloading `procedures.sql` alone is not enough.

## 4. How to run

```bash
pip install -r requirements.txt
cp .env.example .env                  # fill in keys and passwords
python3 app/config.py                 # shows which server / socket will be used

mysql -u root -p < sql/schema.sql
mysql -u root -p < sql/seed_minimal.sql
python3 sql/apply_parking_policy.py apply       # parking tables and columns; procedures.sql needs them
mysql -u root -p campusflow < sql/procedures.sql
mysql -u root -p campusflow < sql/triggers.sql
mysql -u root -p campusflow < sql/jobs.sql
mysql -u root -p campusflow < sql/views.sql
mysql -u root -p campusflow < sql/parking_policy_phase_b.sql
mysql -u root -p campusflow < sql/roles.sql     # always last; re-run after reloading procedures / views
python3 sql/create_accounts.py
mysql -u root -p campusflow < sql/events.sql    # the every-minute schedule; not needed for the tests
mysql -u root -p campusflow < sql/parking_policy_events.sql    # the same for overstay fees

bash sql/run_all_tests.sh             # dev server only: rebuilds campusflow, replaces cf_* accounts, restores them from .env
mysql -u root -p campusflow < sql/events.sql    # again: the tests rebuild the database without events
mysql -u root -p campusflow < sql/parking_policy_events.sql
python3 sql/seed_demo.py              # optional demo data, also lost in the rebuild
python3 sim/gate_simulator.py --vehicles 200 --guests 40 --requests 10000 --threads 8
```

The MySQL server must run in campus time: `time_zone = '+07:00'`.

---

## 5. Notes for each teammate

- **Database (Quyen, Linh):** review the `procedures.sql` diff and the two schema changes.
- **Web (Le Hai Ngoc):** use `app/db.py` (one pool per account, `request_connection(pool, user_id)`);
  direct INSERT / UPDATE must `commit()`; **every writing procedure first COMMITs whatever is pending**
  on the connection, so never call one in the middle of a multi-step write (put the steps in one procedure);
  new reject reason `OWNER_INACTIVE`; never test `if user_id:` (the system actor is 0);
  login = `cf_auth` pool + `sp_auth_lookup` + bcrypt check; gates must send a new
  `request_id` after `REQUEST_CONFLICT`.
- **Analytics:** analyst views are `v_an_sessions`, `v_an_events`, `v_an_alerts`. Group person-type statistics by the type at entry.
  Bulk-loading persons / cards as root adds one audit row each (system actor).
- **After a schema change:** regenerate `campusflow.dbml`, and rerun the scripts in
  `docs/erd/figures/` (`erd_physical.py` draws `docs/erd/campusflow_physical_erd.png`).

## 6. Open items

| Item | Status |
|---|---|
| Separate gate account (`cf_gate`) | not split; the simulator and guard web share `cf_guard` |
| Flask web app | gates cannot be renamed or deactivated, and an inactive lane or policy cannot be reactivated, from the web. Login has no limit on failed attempts |
