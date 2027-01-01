# 📌 VinUni CampusFlow Database

**A Centralized Multi-Gate Vehicle Access Management System for VinUniversity**

COMP3030 – Database and Database Systems · Final Group Project · Fall 2026

---

## 📄 Brief Description

From our daily use, VinUniversity currently operates two vehicle gates; the campus map marks five, and more may be opened in the future. In our daily use of the gates, a vehicle has to exit through the same gate it entered, presumably so that nobody can take another person's vehicle. We believe the rule exists because the gates do not share data. It is inconvenient for drivers and gives no support for lending a vehicle to someone else.

**CampusFlow** replaces this gate-bound control with **one centralized MySQL database shared by every gate**. Access control moves from the *gate* to the *data*: anyone with a valid authorization can take the vehicle out, through any gate.

Key ideas:

- **Vehicle-centered sessions.** Each visit to campus is a parking session. Entry opens a session and exit closes it, recording the lane (and so the gate) and the time.
- **At most one open session per vehicle**, guaranteed at the database level even when several gates process the same vehicle at the same moment.
- **Owner-controlled access.** Each registered vehicle has one owner, who holds the vehicle's permit. The owner's card can always enter and exit. To let someone else drive the vehicle, the owner generates a short-lived, single-use **access code** (shown as a QR code) on the website.
- **Guest passes** for visitors, delivery drivers and unregistered vehicles, issued by guards.
- **Traffic analytics** by hour, day, month, gate, vehicle type and person type to support campus operations.

The campus already uses license plate recognition (LPR) cameras. This project does not integrate hardware: camera and card-reader input is **simulated** by a request simulator that calls the same stored procedures a real gate would.

> Parking slot allocation and capacity management are out of scope: the university does not limit parking slots, so the number of vehicles on campus is simply the number of open sessions.

---

## 🎯 Functional & Non-functional Requirements

### Functional Requirements

**Gate operations**

- FR1. Process entry requests at an IN lane: identify the vehicle by its plate, then accept the owner's card, a valid ENTRY access code, or a guest pass.
- FR2. Validate entry against the blacklist, permit or pass validity, and access policies by person type, vehicle type, gate and time window (including windows that cross midnight).
- FR3. Reject an entry if the vehicle already has an open session, and raise an alert.
- FR4. Process exit requests at an OUT lane of **any active gate**, accepting the owner's card, a valid EXIT access code of the vehicle, or the session's guest pass.
- FR5. Let guards perform a manual override for exceptions (e.g. mismatched credentials), with a required reason and an alert for every override.
- FR6. Handle retried requests idempotently using a unique `request_id`.

**Access codes and guest passes**

- FR7. Let vehicle owners generate two kinds of single-use access code, shown as a QR code:
  - an **ENTRY code**, for a vehicle not on campus;
  - an **EXIT code**, for a vehicle that already has an open session.
- FR8. Keep at most one valid access code per vehicle: generating a new code revokes the previous one, and the owner can cancel a code at any time. Codes expire 1 hour after creation and are single-use.
- FR9. Let guards issue single-use guest passes (one entry and its exit) to visitors, delivery drivers and unregistered vehicles, each with an expiry time at most 7 days ahead, and cancel a pass that has not been used.

**Entity management (web)**

- FR10. Create and search (with filtering and sorting) persons, vehicles, access policies, permits, gates, lanes and blacklist entries, and update them where the business rules allow. A vehicle changes only when a guest vehicle is given an owner or when it is sold, and it is retired only through a sale. Records with history are deactivated, retired or revoked instead of deleted; only unused policies and bans that have not started can be deleted. All queries use parameterized SQL.
- FR11. Let owners view their vehicle's entry/exit history and manage their access codes.

**Monitoring and analytics**

- FR12. Show the current number of vehicles on campus, by vehicle type and person type.
- FR13. Detect overstays and expired guest passes automatically (scheduled event), and raise each alert only once per session.
- FR14. Provide daily, monthly and yearly traffic statistics by gate, vehicle type and person type, using `GROUP BY` and window functions.
- FR15. Provide reports on peak hours, average dwell time, cross-gate exits and delivery traffic.

**Authentication**

- FR16. Role-based login to the website for Guard, Vehicle Owner, Admin and Analyst. A person may hold several accounts, at most one per role.

### Non-functional Requirements

- **Consistency:** each vehicle has at most one open session, enforced by a `UNIQUE` constraint on a generated column plus row locking (`SELECT ... FOR UPDATE`) with a fixed lock order (vehicle → session → code / permit / pass). The same generated-column technique enforces at most one valid access code per vehicle.
- **Concurrency:** different vehicles are processed in parallel at different gates without unnecessary contention; requests for the same vehicle are serialized.
- **Integrity:** primary keys, foreign keys (including composite FKs that tie sessions, codes, passes and events to the same vehicle) and `CHECK` constraints (e.g. exit time ≥ entry time; exactly one authorization source per session: permit XOR guest pass); normalization analysed for all 21 relations: 18 are in BCNF; `vehicles` and `parking_area_assignments` are in 2NF and `parking_violations` is in 1NF, each kept that way on purpose. Values fixed when a row is created, such as `access_codes.expires_at`, are treated as historical facts. Details: Section 2.2 and Appendix C of the [final report](docs/report/CampusFlow_report.pdf), and [`docs/ERD_schema.md`](docs/ERD_schema.md).
- **Security:**
  - One MySQL account per role (`cf_guard`, `cf_owner`, `cf_admin`, `cf_analyst`) with least-privilege grants (MySQL roles in `sql/roles.sql`, column-level `UPDATE` for admins), plus `cf_auth`, which can only run the login lookup. The Flask backend keeps a separate connection pool for each account and runs every request with the account of the logged-in user's role, never with a shared privileged account.
  - Procedures run with `SQL SECURITY DEFINER`; the guard account can only execute the gate procedures and read masked views, owners only reach their own data through procedures, analysts only read analytical views.
  - The backend declares the logged-in user on each request (`SET @app_user_id`); every procedure with a user parameter refuses any other caller, and audit triggers refuse application writes without it.
  - Parameterized queries to prevent SQL injection.
  - Website passwords hashed with bcrypt in the application layer; the database stores only the hash.
  - Access codes stored as a keyed HMAC computed in the application layer.
  - License plates and card UIDs stored as keyed HMAC-SHA256 (for lookup, one key per purpose), plates and phone numbers additionally encrypted with AES-256-GCM (`app/crypto.py`), and plates as a masked value for guards, never as raw text. Keys are kept outside the database and the repository.
- **Auditability:** every well-formed gate request is logged in `gate_events`, including rejected ones (with a fixed list of reject reasons). `gate_events` and `audit_logs` are append-only (triggers), and every administrative change is recorded in `audit_logs` with the admin who made it (never password hashes, phone ciphertext or card UIDs).
- **Performance:** indexes chosen from the query workload and measured with `EXPLAIN` / `EXPLAIN ANALYZE` before and after, at 10k and 100k gate events (1M as a stretch goal).
- **Scalability:** supports N gates with N lanes each; a new gate or lane needs no schema change.
- **Reproducibility:** the whole system can be rebuilt from the SQL scripts and seed data in this repository.

---

## 🧱 Database Design (ERD v3.3)

Full design: relational schema, constraints, column semantics, normalization and business rules in [`docs/ERD_schema.md`](docs/ERD_schema.md); explanation in Vietnamese in [`docs/ERD_giai_thich.md`](docs/ERD_giai_thich.md).
Physical ERD: [`docs/erd/campusflow_physical_erd.png`](docs/erd/campusflow_physical_erd.png) (DBML source for dbdiagram.io: [`docs/erd/campusflow.dbml`](docs/erd/campusflow.dbml)). Report figures (overview and details by group): [`docs/erd/figures/`](docs/erd/figures/).

![CampusFlow physical ERD](docs/erd/campusflow_physical_erd.png)

| Group | Table | Purpose |
|---|---|---|
| People & accounts | `person_types` | STUDENT, TRAINEE, FACULTY_STAFF, VISITOR, DELIVERY |
| | `persons` | Registered people (visitors and delivery drivers are not stored here) |
| | `app_users` | Website accounts, at most one per person per role |
| Vehicles & credentials | `vehicle_types` | MOTORCYCLE, CAR |
| | `vehicles` | Vehicles with 0..1 owner; plate stored as HMAC + ciphertext + masked text; a sold vehicle's row is RETIRED and a new row is created for the new owner |
| | `permits` | The owner's right to bring the vehicle in, with a validity window; no overlapping permits per vehicle |
| | `cards` | Physical cards of registered people (UID stored as HMAC) |
| | `access_codes` | Single-use ENTRY / EXIT codes generated by the owner; at most one valid per vehicle |
| Gates & rules | `gates` | Physical gates |
| | `gate_lanes` | IN / OUT lanes of a gate, one camera each |
| | `access_policies` | Rules by person type × vehicle type × gate × time window → ALLOW / DENY, priority, max dwell time |
| Guests & restrictions | `guest_passes` | Single-use passes issued by guards to ownerless vehicles, with minimal visitor details |
| | `blacklist` | Vehicles banned from entering, by plate, for a period |
| Gate activity | `parking_sessions` | One visit: entry/exit lane and time, authorization (permit XOR guest pass), credentials used, policy applied |
| Parking policy | `parking_areas` | Designated car, motorbike, EV, charging and dormitory area categories |
| | `parking_registrations` | Visit-specific advance long-stay registration, linked to its gate session |
| | `parking_area_assignments` | Append-only parking-area history for each session |
| | `parking_violations` | Fee snapshots, overstay periods, owner notices and relocation costs |
| | `gate_events` | Append-only log of every gate request, accepted or rejected, including guard overrides |
| Monitoring | `alerts` | DUPLICATE_ENTRY, EXIT_WITHOUT_SESSION, OVERSTAY, EXPIRED_PASS, BLACKLIST_HIT, MANUAL_OVERRIDE |
| | `audit_logs` | Administrative data changes |

Main design decisions:

- **Cards and access codes are separate tables.** A card belongs to a person and is long-lived; an access code belongs to a vehicle and is used once.
- **Gates and lanes are separate.** Procedures receive a `lane_id`; the gate is derived through the lane. A cross-gate exit is an exit whose lane belongs to a different gate than the entry lane.
- **Generated columns + `UNIQUE`** enforce "at most one" rules: `parking_sessions.open_flag` (one open session per vehicle), `access_codes.valid_flag` (one valid code per vehicle), `vehicles.active_plate` (one active row per plate), `gate_events.accepted_session_id` (one accepted IN and OUT event per session) and `alerts.dedupe_session_id` (one alert per session per type, except MANUAL_OVERRIDE).
- **Snapshots at entry.** `parking_sessions.applied_person_type_id` and `applied_max_dwell_minutes` keep the values used at entry, so later changes to a person's type or a policy do not change old statistics or overstay checks.
- **Access policies** are checked on entry only: the highest priority wins, then DENY over ALLOW, then the most specific policy; no match means ALLOW ([`sql/policy_select.sql`](sql/policy_select.sql)). Policies already used by a session are frozen and replaced by a new version.
- **Policy management (Admin).** Policy rule fields are immutable after creation; create a new policy to replace a rule. A policy referenced by a parking session cannot be deleted, but it can be deactivated. Old policies remain in the database for historical session references. When matching policies tie on priority, DENY wins, then the rule matching the most dimensions (person type, vehicle type and gate); a remaining tie uses the lowest policy ID. Deactivation changes status only.
- **Gate and lane management (Admin).** Creating a gate and its default lanes is one transaction: it creates exactly one active IN lane and one active OUT lane, and rolls back the gate if either lane insert fails. Admins can add more lanes, rename or deactivate lanes, and change direction between IN and OUT. Direction changes are audited with the old and new direction, time and Admin actor; the lane's gate cannot be changed. Historical sessions keep their original lane references. The analytics events view uses direction-change audit history to report a lane's direction at event time.
- **OUT lane deactivation.** The Admin page shows the current count of vehicles inside campus. Deactivation is blocked when vehicles remain inside and no other OUT lane is open. An OUT lane is open when both the lane and its gate are active; another OUT lane of the same gate counts. Changing an active OUT lane to IN is blocked in the same case. Every deactivation asks for confirmation.
- **Parking policy (effective 4 January 2027).** See [`docs/parking_policy.md`](docs/parking_policy.md) for the additive upgrade and operational mapping. Guards record area assignments, advance registrations, each improper-parking incident and owner notices; the scheduled job creates one unregistered-overstay fee per period. Admins see fee snapshots and can record post-notice relocation costs. Electric/service classifications, encrypted car contact phones and resident-student status use the existing permissions and audit rules.
- **An inactive owner's vehicle cannot enter** by card, code or guard override (`OWNER_INACTIVE`); if it is already on campus it can still leave.
- **Exit is never blocked by an expired permit or pass.** A vehicle whose permit or pass expired while on campus can still leave; only revoked or suspended credentials are rejected. Alerts never block exit.

Relationships (summary):

- A person owns 0..N vehicles; a vehicle has 0..1 owner (guest vehicles have none).
- A person has 0..N cards and 0..N app accounts; a vehicle has 0..N permits and 0..N access codes (at most one valid).
- A vehicle has 0..N sessions, of which at most one is open.
- Each session is authorized by exactly one permit **or** one guest pass, and has one entry lane and 0..1 exit lane.
- A gate has 1..N lanes. Each gate event references a lane and, when identified, a vehicle, a session and the credential used.

---

## 🖥️ Web Application

| Guard: scan at the gate | Admin: overview |
|---|---|
| ![Guard page after an accepted entry](docs/screenshots/guard-gate.png) | ![Admin dashboard](docs/screenshots/admin-overview.png) |
| **Admin: gates and lanes** | **Analyst: traffic** |
| ![Gate and lane management](docs/screenshots/admin-gates.png) | ![Analyst dashboard](docs/screenshots/analyst.png) |

The figures shown come from synthetic data. The demo accounts are listed under *How to Run*.

---

## 📁 Repository Structure

```
.
├── README.md
├── requirements.txt
├── requirements-lock.txt     # exact versions of the last full test run
├── setup_demo.py             # one command: .env, database, accounts, synthetic traffic, demo data
├── .env.example               # names of every key / password the app needs (copy to .env, never commit)
├── docs/
│   ├── ERD_schema.md          # relational schema (generated), constraints, rules, normalization
│   ├── ERD_giai_thich.md      # ERD explanation (Vietnamese)
│   ├── test_plan.md           # procedure-level and security test plan
│   ├── PROJECT_STATUS.md      # what exists, security design, notes for each part
│   ├── report/                # final report: Markdown source, PDF and build_report.py (see its README)
│   ├── paper/                 # design document: main.pdf, its LaTeX source and the generated DDL appendices
│   ├── screenshots/           # web pages shown in this README
│   ├── benchmark/             # report queries before / after indexes.sql, at 10k and 100k gate events; gate latency
│   └── erd/
│       ├── campusflow_physical_erd.png
│       ├── campusflow.dbml    # for dbdiagram.io
│       └── figures/           # ERD figures of the design document (PDF) and the scripts that draw them
├── app/
│   ├── crypto.py              # HMAC-SHA256 lookups, AES-256-GCM *_enc values, plate masking, keys from env
│   ├── db.py                  # one pool per MySQL account; per-request @app_user_id and cleanup; retry on deadlock
│   ├── config.py              # connection settings of every script, from the environment or .env
│   ├── web.py                 # Flask pages: login, admin, guard, owner, analyst
│   ├── analytics.py           # queries of the admin and analyst dashboards
│   ├── templates/             # HTML pages (Jinja)
│   ├── static/                # styles, chart helpers, font, logo
│   ├── test_web.py            # guard pages and web security (login, roles, CSRF, XSS)
│   ├── test_crypto.py
│   └── test_connection_reuse.py
├── sim/
│   ├── gate_simulator.py      # multi-threaded gate requests through the gate procedures
│   ├── generate_history.py    # synthetic history of 10k / 100k gate events for reports and benchmarks
│   ├── benchmark.py           # EXPLAIN ANALYZE of the report queries, saved in docs/benchmark/
│   └── check_reports.py       # compares every report with totals recomputed from the base tables
└── sql/
    ├── schema.sql             # DDL + integrity triggers (drops and recreates `campusflow`)
    ├── seed_minimal.sql       # lookup data, gates, lanes, access policies
    ├── procedures.sql         # stored procedures: gate entry/exit, overrides, access codes, guest passes,
    │                          #   permits (issue / status), vehicle registration and sales, bans, alerts
    ├── jobs.sql               # scheduled jobs (FR13): overstay / expired-pass alerts, expired codes
    ├── events.sql             # session alerts and expired-code cleanup events
    ├── apply_parking_policy.py # state-based Phase A schema/data migration runner
    ├── parking_policy_phase_b.sql # policy procedures, triggers, views and definer grants
    ├── parking_policy_events.sql # parking-policy overstay event only
    ├── parking_policy.sql     # historical combined source; not used by supported setup
    ├── triggers.sql           # system actor, append-only logs, locked columns, audit_logs
    ├── views.sql              # guard / analyst views, owner read procedures, login lookup
    ├── indexes.sql            # indexes for the report queries, loaded after the data
    ├── reports_traffic.sql    # traffic reports by day, month and year with window functions (FR14)
    ├── check_reports.sql      # reports on occupancy, peak hours, dwell time, cross-gate exits, deliveries, alerts
    ├── roles.sql              # MySQL roles r_guard, r_owner, r_admin, r_analyst, r_auth and their grants
    ├── create_accounts.py     # creates the cf_* login accounts from .env and gives each its role
    ├── seed_demo.py          # demo accounts, vehicles, cards, permits and guest passes
    ├── policy_select.sql      # reference query for choosing the access policy
    ├── test_constraints.sql   # constraint smoke tests (37 expected rejections)
    ├── run_tests.py           # runs test_constraints.sql and reports PASS / FAIL
    ├── test_concurrency_db.py # DB-level race tests (same vehicle, same EXIT code)
    ├── test_procedures.py     # procedure tests (test plan P, R, Q, T)
    ├── test_concurrency_procs.py # procedure race tests (test plan C1-C9, C11-C17, R27)
    ├── test_audit.py          # triggers: append-only, audit actor and content, locked columns
    ├── test_admin_procs.py    # register vehicle, permit status, lift ban, resolve alert
    ├── test_parking_policy.py # parking policy: vehicle details, areas, fees, long-stay registration
    ├── test_actor_match.py    # every procedure with a user refuses a caller other than @app_user_id
    ├── test_owner_isolation.py # owners see only their own vehicles, history and codes
    ├── test_permissions.py    # least privilege with the real accounts; login lookup
    ├── proc_testlib.py        # shared fixtures for the procedure test files
    ├── sec_testlib.py         # shared harness for the security test files
    ├── run_all_tests.sh       # runs every suite
    ├── schema_doc.py          # regenerates the schema section of docs/ERD_schema.md
    └── to_dbml.py             # exports the live schema to DBML
```

---

## ▶️ How to Run

Requirements: MySQL 8.4 LTS (≥ 8.0.18; all tests pass on 8.4.2 and 8.0.46) and Python 3.

**Quick start** (needs the `mysql` client on the PATH):

```bash
pip install -r requirements.txt    # or requirements-lock.txt for the exact versions tested
python3 setup_demo.py              # .env with random keys, database, accounts, traffic, demo data
python3 app/web.py                 # http://127.0.0.1:5000
```

`setup_demo.py` keeps values already in `.env` and stops if `campusflow` exists. Fresh setup also requires no existing managed MySQL accounts or roles; it checks before any database mutation and fails closed if metadata cannot be inspected. `--reset` is destructive: it skips this check, drops the database with all its data, and rebuilds it together with the managed accounts and roles. The demo password is `CF_DEMO_PASSWORD` in `.env`. The event scheduler must already be ON.

**Step by step**, the same work by hand:

```bash
pip install -r requirements.txt
cp .env.example .env          # then fill in keys and passwords (see the comments in the file)

# 1. Fresh install only (WARNING: schema.sql drops any existing `campusflow` database).
#    setup_demo.py performs a server-account/role collision check before mutation.
mysql -u root -p < sql/schema.sql
mysql -u root -p < sql/seed_minimal.sql
python3 sql/apply_parking_policy.py apply
mysql -u root -p campusflow < sql/procedures.sql
mysql -u root -p campusflow < sql/triggers.sql
mysql -u root -p campusflow < sql/jobs.sql
mysql -u root -p campusflow < sql/views.sql
mysql -u root -p campusflow < sql/parking_policy_phase_b.sql
mysql -u root -p campusflow < sql/roles.sql
python3 sql/create_accounts.py   # cf_guard, cf_owner, cf_admin, cf_analyst, cf_auth from .env

# Optional: twelve months of synthetic traffic ending now, so that the dashboards and reports have data.
# Run it before seed_demo.py and before any gate scan: it needs a database without gate events.
python3 sim/generate_history.py --events 10000 --end "$(date '+%Y-%m-%d %H:%M')"

# Optional: demo data (5 web accounts, vehicles, cards, permits, guest passes; CF_DEMO_PASSWORD in .env).
python3 sql/seed_demo.py
# Indexes follow the data load.
mysql -u root -p campusflow < sql/indexes.sql
mysql -u root -p campusflow < sql/events.sql
mysql -u root -p campusflow < sql/parking_policy_events.sql

# 2. All tests (drops and rebuilds `campusflow`; replaces the cf_* accounts, then restores them from .env)
MYSQL="mysql -u root -p" bash sql/run_all_tests.sh
#    The rebuilt database has no events, no demo data and no report indexes. Load them again before
#    a demo; without the events, no OVERSTAY / EXPIRED_PASS alert or overstay fee will appear by itself:
python3 sim/generate_history.py --events 10000 --end "$(date '+%Y-%m-%d %H:%M')"
python3 sql/seed_demo.py
mysql -u root -p campusflow < sql/indexes.sql
mysql -u root -p campusflow < sql/events.sql
mysql -u root -p campusflow < sql/parking_policy_events.sql
#    Check: this must list ev_session_alerts, ev_revoke_expired_codes and ev_parking_policy_violations.
mysql -u root -p -e "SHOW EVENTS FROM campusflow"

# 3. Web app: http://127.0.0.1:5000 (needs FLASK_SECRET_KEY in .env and the accounts of step 1).
#    FLASK_DEBUG=1 turns on reload and the debugger, for development only.
python3 app/web.py
#    Port 5000 already in use (on macOS often by AirPlay Receiver)? Use another one:
#    PYTHONPATH=app python3 -m flask --app app/web.py run --port 5001

# 4. Gate simulator (keys from .env; --ephemeral-keys for throwaway keys)
python3 sim/gate_simulator.py --vehicles 200 --guests 40 --requests 10000 --threads 8

# 5. Benchmark of the report queries. Needs a freshly built database: the SQL files of step 1 up to
#    roles.sql, without events, demo data or indexes. Use --events 100000 and *_100k for the larger run.
python3 sim/generate_history.py --events 10000
python3 sim/benchmark.py before_10k
mysql -u root -p campusflow < sql/indexes.sql
python3 sim/benchmark.py after_10k
#    Report totals against the base tables, on the same data:
python3 sim/check_reports.py
```

### Demo accounts

`seed_demo.py` creates these web accounts. All use the password set as `CF_DEMO_PASSWORD` in `.env`. Names, plates and cards are invented.

| Username | Role | Try |
|---|---|---|
| `demo.admin` | Admin | Manage people, vehicles, permits, gates, lanes, policies and bans |
| `demo.guard` | Guard | Scan plate `30X-000.02` with card `04:DE:00:00:00:00:01` at an IN lane, then at an OUT lane of the other gate |
| `demo.owner1` | Vehicle owner | Create an access code (QR image); see the visit history |
| `demo.owner2` | Vehicle owner | Plate `29X1-000.04` (card `04:DE:00:00:00:00:02`) has an expired permit, so entry is refused |
| `demo.analyst` | Analyst | Traffic dashboard, filters and CSV export |

Between 22:00 and 06:00 the sample policies close the Side gate for entry; use the Main gate then.

### Notes

`--seed N` repeats the same plates and cards, so with the keys from `.env` a second run with the same seed needs a clean database (step 1 again); otherwise it stops with a `Duplicate entry` error. Without `--seed`, or with `--ephemeral-keys`, no reset is needed.

The MySQL server must run in campus local time (`time_zone = '+07:00'`, see the conventions in `schema.sql`); access policies compare `NOW()` with local opening hours.

The 4 January 2027 parking policy is implemented in [`docs/parking_policy.md`](docs/parking_policy.md). Fresh setup uses the Phase A runner, then Phase B and its separate event file; do not execute the historical combined `sql/parking_policy.sql`. For an existing database, do not rerun `setup_demo.py`; Phase A, Phase B and the parking event have already been separately deployed and verified on the current database. Do not casually rerun `roles.sql` or `events.sql`, which rebuild role grants and replace their managed events respectively. The event scheduler must already be ON. The one-working-day calculation excludes weekends; the notice does not define a holiday calendar.

To run one suite by hand, rebuild with step 1, then `python3 sql/run_tests.py sql/test_constraints.sql`, `python3 sql/test_concurrency_db.py`, or any of the other `test_*.py` files (suites 3-11 in `run_all_tests.sh` can share one database).

Connection settings for every script, test and the simulator live in one place, `app/config.py`: it reads `CF_DB_HOST` / `CF_DB_PORT` or `CF_DB_SOCKET` and `CF_SETUP_USER` / `CF_SETUP_PASSWORD` from the environment or `.env`, and with nothing set it finds the local socket on Linux (`/var/run/mysqld/mysqld.sock`) or macOS (`/tmp/mysql.sock`), else uses TCP `127.0.0.1:3306`. `python3 app/config.py` prints what it will use. On macOS with a root password, put `CF_SETUP_PASSWORD=...` in `.env` and run the same commands; `run_all_tests.sh` passes the settings to the `mysql` client too. The backend uses `app/db.py`: one pool per `cf_*` account, `SET @app_user_id` for the logged-in user on every request (audit triggers and procedures refuse writes without it). Never commit passwords or HMAC / encryption keys: they live in `.env` (ignored by Git).

After changing `schema.sql`, regenerate the docs:

```bash
python3 sql/schema_doc.py   # schema section of docs/ERD_schema.md
python3 sql/to_dbml.py      # docs/erd/campusflow.dbml
# report figures (pip install pymupdf)
(cd docs/erd/figures && python3 erd_overview.py ../campusflow.dbml . && python3 erd_details.py ../campusflow.dbml .)
(cd docs/paper && python3 make_ddl.py)   # DDL appendix of the design document
```

---

## 🔧 Tech Stack

| Layer | Technology |
|---|---|
| Database | MySQL 8.4 LTS (≥ 8.0.18 required for `CHECK` constraints and `EXPLAIN ANALYZE`), InnoDB, event scheduler |
| Database tools | MySQL Workbench, MySQL CLI, dbdiagram.io |
| Backend | Python 3 + Flask, `mysql-connector-python` (parameterized queries, one connection pool per role), bcrypt |
| Frontend | HTML, CSS, JavaScript, Bootstrap, Chart.js |
| Gate simulator & tests | Python scripts (multi-threaded concurrent requests) |
| Version control | Git + GitHub |

---

## 👥 Team Members and Roles

| Member | Role | Responsibilities |
|---|---|---|
| Nguyen Minh Quyen | Database Architect | Requirements, ERD, normalization, DDL, procedures for gates, codes, passes, permits and sales, constraint and concurrency tests, design document |
| Huynh Le Hoang Ngoc | Security & Testing | MySQL roles and grants, views, triggers, encryption, admin procedures, scheduled jobs, gate simulator, security tests, guard pages (with Le Hai Ngoc) |
| Pham Thao Linh | Analytics & Performance | Synthetic data, traffic reports with window functions, peak-hour / dwell-time / cross-gate / delivery reports, indexing, `EXPLAIN` benchmarks |
| Le Hai Ngoc | Web Developer | Flask backend, role-based login, admin CRUD pages, owner pages, admin and analyst dashboards |

---

## 📅 Project Timeline

| Date | Milestone | Planned activities |
|---|---|---|
| Sun, Dec 13 | Team registration & topic selection | Finalize the topic, create the repository and README |
| Dec 14 – Dec 17 | Requirements & conceptual design | Describe the current gate rule from the team's own use of the gates, define business rules, draft the ERD |
| Fri, Dec 18 | Peer review | Review other teams' proposals, collect feedback on ours |
| Dec 18 – Dec 24 | Logical & physical design, core implementation | Normalize the schema, write the DDL and seed data, implement the entry/exit procedures, access codes and guest passes, write integrity and concurrency tests alongside each procedure, set up roles and grants, build the gate simulator and the Flask skeleton |
| Dec 25 – Dec 31 | Finishing & performance | Finalize triggers and scheduled events, views and reports, indexing benchmarks (10k and 100k events), dashboard, demo rehearsal |
| Mon, Dec 28 | Design document submission | ERD, DDL scripts, task division |
| Fri, Jan 1 | Final submission | Report (PDF), slides (PDF), final code on GitHub |
| Fri, Jan 8 | Final presentation | 10–15 minute demo: CRUD, gate scenarios, concurrency, reports, admin functions |

Stretch goals, only if the core is finished: 1M-event benchmark, partitioned gate events, automated data retention.
