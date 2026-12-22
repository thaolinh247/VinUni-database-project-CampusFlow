# CampusFlow — project status (Dec 22, 2026)

COMP3030 final project. One MySQL database shared by every campus gate: access control
lives in the data, so a vehicle can leave through any gate and the database itself
guarantees one open session per vehicle, even when gates race.

This page sums up where the project stands after the security and testing work of
Dec 20-22 (branch `feature/security-testing`), what changed, and what is still open.

---

## 1. What exists now

| Layer | Files | State |
|---|---|---|
| Schema (ERD v3.2) | `sql/schema.sql`, `sql/seed_minimal.sql` | done; 17 tables, 3NF with justified redundancy (`docs/ERD_schema.md`) |
| Gate and business procedures | `sql/procedures.sql` | done; entry / exit, overrides, access codes, guest passes, permits (issue, suspend / revoke), vehicle registration and sale, bans, alerts |
| Security triggers | `sql/triggers.sql` | **new**; append-only logs, audit, locked columns, system actor |
| Read paths | `sql/views.sql` | **new**; guard and analyst views, owner procedures, login lookup |
| Roles and grants | `sql/roles.sql`, `sql/create_accounts.py` | **new**; five least-privilege roles and login accounts |
| Application layer | `app/config.py`, `app/crypto.py`, `app/db.py` | **new**; connection settings, HMAC / AES-GCM, pooled connections per role |
| Gate simulator | `sim/gate_simulator.py` | **new**; multi-threaded gate traffic through the real procedures |
| Tests | `sql/run_all_tests.sh` (12 suites) | 234 automated checks + a simulator run, all passing on MySQL 8.0.46 (over the socket and over TCP) |
| Web app (Flask) | — | not started; `app/db.py` and `app/crypto.py` are ready for it |
| Scheduled events (FR13) | — | not started, no owner yet |
| Indexes / benchmark | — | not started; the simulator can generate 10k / 100k gate events |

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
Every procedure with a user parameter refuses a caller other than `@app_user_id`;
audit triggers refuse application writes without it. Changes made outside the app
(root maintenance, scheduled events) are recorded as the **system actor**, user 0,
which cannot log in and cannot be edited.

**Audit.** `gate_events` and `audit_logs` are append-only. Every admin change to persons,
accounts, cards, gates, lanes, policies, bans and type lists writes one `audit_logs` row
with the admin's id; vehicles and permits are audited by their procedures. Password
hashes, phone ciphertext and card UIDs never enter the audit JSON.

**Rules the DDL could not express, now enforced by triggers.** Persons are never
VISITOR / DELIVERY; a card keeps its holder; a lane keeps its gate and direction; person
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

## 4. How to run

```bash
pip install -r requirements.txt
cp .env.example .env                  # fill in keys and passwords
python3 app/config.py                 # shows which server / socket will be used

mysql -u root -p < sql/schema.sql
mysql -u root -p < sql/seed_minimal.sql
mysql -u root -p campusflow < sql/procedures.sql
mysql -u root -p campusflow < sql/triggers.sql
mysql -u root -p campusflow < sql/views.sql
mysql -u root -p campusflow < sql/roles.sql     # always last; re-run after reloading procedures / views
python3 sql/create_accounts.py

bash sql/run_all_tests.sh             # dev server only: rebuilds campusflow, creates / drops cf_* accounts
python3 sim/gate_simulator.py --vehicles 200 --guests 40 --requests 10000 --threads 8
```

The MySQL server must run in campus time: `time_zone = '+07:00'`.

---

## 5. Notes for each teammate

- **Database (Quyen, Linh):** review the `procedures.sql` diff and the two schema changes.
  `sp_issue_guest_pass` still returns a raw `Duplicate entry` error when two guards issue a
  pass for the same new plate at the same instant (data stays correct; message only).
- **Web (Le Hai Ngoc):** use `app/db.py` (one pool per account, `request_connection(pool, user_id)`);
  direct INSERT / UPDATE must `commit()`; never test `if user_id:` (the system actor is 0);
  login = `cf_auth` pool + `sp_auth_lookup` + bcrypt check; gates must send a new
  `request_id` after `REQUEST_CONFLICT`.
- **Analytics:** analyst views are `v_an_sessions`, `v_an_events`, `v_an_alerts`; names and
  columns are a proposal to confirm. Group person-type statistics by the type at entry.
  Bulk-loading persons / cards as root adds one audit row each (system actor).
- **Whoever keeps the dbdiagram:** re-export `docs/erd/campusflow_physical_erd.png`
  (new column `gate_events.request_fingerprint`); `campusflow.dbml` is already regenerated.

## 6. Open items

| Item | Status |
|---|---|
| Scheduled events (FR13: revoke expired codes, OVERSTAY, EXPIRED_PASS) | no owner; system actor ready for them |
| Procedure definer | still `root`; a locked `cf_definer` account would be tighter (accepted risk for now) |
| Analyst view names | to confirm with the reports owner |
| Separate gate account (`cf_gate`) | not split; the simulator and guard web share `cf_guard` |
| Indexes and EXPLAIN ANALYZE at 10k / 100k events | next step; simulator ready |
| Flask web app | not started |
