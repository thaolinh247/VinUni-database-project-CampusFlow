# 📌 VinUni CampusFlow Database

**A Centralized Multi-Gate Vehicle Access Management System for VinUniversity**

COMP3030 – Database and Database Systems · Final Group Project · Fall 2026

---

## 📄 Brief Description

VinUniversity currently operates two vehicle gates, and more gates may be opened in the future. Based on our observation (to be confirmed with campus security), a vehicle has to exit through the same gate it entered, so that nobody can take another person's vehicle. We believe the rule exists because the gates do not share data. It is inconvenient for drivers and gives no support for lending a vehicle to someone else.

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

## 🚦 Project Status (Dec 20)

| Part | Status |
|---|---|
| ERD v3.2, relational schema (17 tables, 3NF + justified redundancy) | ✅ Done — [`docs/ERD_schema.md`](docs/ERD_schema.md) |
| DDL with PK / FK / UNIQUE / CHECK, generated columns, integrity triggers | ✅ Done — [`sql/schema.sql`](sql/schema.sql) |
| Reference data (person/vehicle types, gates, lanes, policies) | ✅ Done — [`sql/seed_minimal.sql`](sql/seed_minimal.sql) |
| Constraint tests (41 expected rejections) and DB-level concurrency tests | ✅ Passing on MySQL 8.0.46 |
| Procedure-level test plan | ✅ Written — [`docs/test_plan.md`](docs/test_plan.md) |
| Entry / exit / override / access-code / guest-pass procedures | ⏳ In progress (until Dec 24) |
| MySQL roles and grants, append-only log triggers, scheduled events | ⏳ Planned |
| Gate simulator, synthetic data, views and reports, index benchmarks | ⏳ Planned |
| Flask web app and dashboard | ⏳ Planned |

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
- FR8. Keep at most one valid access code per vehicle: generating a new code revokes the previous one, and the owner can cancel a code at any time. Codes expire 1 hour after creation and are revoked after 5 failed scans for the same vehicle (`CODE_LOCKED` alert).
- FR9. Let guards issue single-use guest passes (one entry and its exit) to visitors, delivery drivers and unregistered vehicles, each with an expiry time.

**Entity management (web)**

- FR10. Full CRUD (with search, filtering and sorting) for persons, vehicles and access policies; create/deactivate for permits, gates, lanes and blacklist entries. All queries use parameterized SQL.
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
- **Integrity:** primary keys, foreign keys (including composite FKs that tie sessions, codes, passes and events to the same vehicle) and `CHECK` constraints (e.g. exit time ≥ entry time; exactly one authorization source per session: permit XOR guest pass); schema normalized to 3NF, with each redundancy justified in [`docs/ERD_schema.md`](docs/ERD_schema.md).
- **Security:**
  - One MySQL account per role (`cf_guard`, `cf_owner`, `cf_admin`, `cf_analyst`) with least-privilege grants. The Flask backend keeps a separate connection pool for each account and runs every request with the account of the logged-in user's role, never with a shared privileged account.
  - Procedures run with `SQL SECURITY DEFINER`; the guard account can only execute the gate procedures and read masked views.
  - Prepared statements to prevent SQL injection.
  - Website passwords hashed with bcrypt in the application layer; the database stores only the hash.
  - Access codes stored as a keyed HMAC computed in the application layer.
  - License plates and card UIDs stored as keyed HMAC (for lookup), and plates additionally as an encrypted value and a masked value, never as raw text. Keys are kept outside the database and the repository.
- **Auditability:** every gate request is logged in `gate_events`, including rejected ones (with a fixed list of reject reasons). Logs are append-only and protected by triggers, and administrative changes are recorded in `audit_logs`.
- **Performance:** indexes chosen from the query workload and measured with `EXPLAIN` / `EXPLAIN ANALYZE` before and after, at 10k and 100k gate events (1M as a stretch goal).
- **Scalability:** supports N gates with N lanes each; a new gate or lane needs no schema change.
- **Reproducibility:** the whole system can be rebuilt from the SQL scripts and seed data in this repository.

---

## 🧱 Database Design (ERD v3.2)

Full design: relational schema, constraints, column semantics, normalization and business rules in [`docs/ERD_schema.md`](docs/ERD_schema.md); explanation in Vietnamese in [`docs/ERD_giai_thich.md`](docs/ERD_giai_thich.md).
Physical ERD: [`docs/erd/campusflow_physical_erd.png`](docs/erd/campusflow_physical_erd.png) (DBML source for dbdiagram.io: [`docs/erd/campusflow.dbml`](docs/erd/campusflow.dbml)).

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
| | `gate_events` | Append-only log of every gate request, accepted or rejected, including guard overrides |
| Monitoring | `alerts` | DUPLICATE_ENTRY, EXIT_WITHOUT_SESSION, OVERSTAY, EXPIRED_PASS, CODE_LOCKED, BLACKLIST_HIT, MANUAL_OVERRIDE |
| | `audit_logs` | Administrative data changes |

Main design decisions:

- **Cards and access codes are separate tables.** A card belongs to a person and is long-lived; an access code belongs to a vehicle and is used once.
- **Gates and lanes are separate.** Procedures receive a `lane_id`; the gate is derived through the lane. A cross-gate exit is an exit whose lane belongs to a different gate than the entry lane.
- **Generated columns + `UNIQUE`** enforce "at most one" rules: `parking_sessions.open_flag` (one open session per vehicle), `access_codes.valid_flag` (one valid code per vehicle), `vehicles.active_plate` (one active row per plate), `gate_events.accepted_session_id` (one accepted IN and OUT event per session) and `alerts.dedupe_session_id` (one alert per session per type, except MANUAL_OVERRIDE).
- **Snapshots at entry.** `parking_sessions.applied_person_type_id` and `applied_max_dwell_minutes` keep the values used at entry, so later changes to a person's type or a policy do not change old statistics or overstay checks.
- **Access policies** are checked on entry only: the highest priority wins, then DENY over ALLOW, then the most specific policy; no match means ALLOW ([`sql/policy_select.sql`](sql/policy_select.sql)). Policies already used by a session are frozen and replaced by a new version.
- **Exit is never blocked by expiry.** A vehicle whose permit or pass expired while on campus can still leave; only revoked or suspended credentials are rejected. Alerts never block exit.

Relationships (summary):

- A person owns 0..N vehicles; a vehicle has 0..1 owner (guest vehicles have none).
- A person has 0..N cards and 0..N app accounts; a vehicle has 0..N permits and 0..N access codes (at most one valid).
- A vehicle has 0..N sessions, of which at most one is open.
- Each session is authorized by exactly one permit **or** one guest pass, and has one entry lane and 0..1 exit lane.
- A gate has 1..N lanes. Each gate event references a lane and, when identified, a vehicle, a session and the credential used.

---

## 📁 Repository Structure

```
.
├── README.md
├── requirements.txt
├── docs/
│   ├── ERD_schema.md          # relational schema (generated), constraints, rules, normalization
│   ├── ERD_giai_thich.md      # ERD explanation (Vietnamese)
│   ├── test_plan.md           # procedure-level test plan
│   └── erd/
│       ├── campusflow_physical_erd.png
│       └── campusflow.dbml    # for dbdiagram.io
└── sql/
    ├── schema.sql             # DDL + integrity triggers (drops and recreates `campusflow`)
    ├── seed_minimal.sql       # lookup data, gates, lanes, access policies
    ├── policy_select.sql      # reference query for choosing the access policy
    ├── test_constraints.sql   # constraint smoke tests (41 expected rejections)
    ├── run_tests.py           # runs test_constraints.sql and reports PASS / FAIL
    ├── test_concurrency_db.py # DB-level race tests (same vehicle, same EXIT code)
    ├── schema_doc.py          # regenerates the schema section of docs/ERD_schema.md
    └── to_dbml.py             # exports the live schema to DBML
```

---

## ▶️ How to Run

Requirements: MySQL 8.4 LTS (≥ 8.0.18; tests so far run on 8.0.46) and Python 3.

```bash
pip install -r requirements.txt

# 1. Build the database (WARNING: drops any existing `campusflow` database)
mysql -u root -p < sql/schema.sql
mysql -u root -p < sql/seed_minimal.sql

# 2. Constraint tests: every line must print PASS, ending with "FAILED CHECKS: 0"
python3 sql/run_tests.py sql/test_constraints.sql

# 3. Concurrency tests: rebuild a fresh database first (steps in 1), then
python3 sql/test_concurrency_db.py
```

The Python scripts currently connect as `root` through the local socket `/var/run/mysqld/mysqld.sock`; change the `connect(...)` call at the top of each script if your MySQL setup differs. Never commit passwords or HMAC / encryption keys: put them in a local `.env` file (ignored by Git).

After changing `schema.sql`, regenerate the docs:

```bash
python3 sql/schema_doc.py   # schema section of docs/ERD_schema.md
python3 sql/to_dbml.py      # docs/erd/campusflow.dbml
```

---

## 🔧 Tech Stack

| Layer | Technology |
|---|---|
| Database | MySQL 8.4 LTS (≥ 8.0.18 required for `CHECK` constraints and `EXPLAIN ANALYZE`), InnoDB, event scheduler |
| Database tools | MySQL Workbench, MySQL CLI, dbdiagram.io |
| Backend | Python 3 + Flask, `mysql-connector-python` (prepared statements, one connection pool per role), bcrypt |
| Frontend | HTML, CSS, JavaScript, Bootstrap, Chart.js |
| Gate simulator & tests | Python scripts (multi-threaded concurrent requests) |
| Version control | Git + GitHub |

---

## 👥 Team Members and Roles

| Member | Role | Responsibilities |
|---|---|---|
| Nguyen Minh Quyen | Team Lead & Database Architect | Requirements, ERD, normalization, DDL, entry/exit stored procedures |
| Huynh Le Hoang Ngoc | Security & Testing | MySQL roles and grants, hashing and encryption, triggers, gate simulator, integrity and concurrency tests |
| Pham Thao Linh | Analytics & Performance | Synthetic data, views, window-function reports, indexing, `EXPLAIN` benchmarks |
| Le Hai Ngoc | Web Developer | Flask backend, role-based login, CRUD pages, owner pages, dashboard |

---

## 📅 Project Timeline

| Date | Milestone | Planned activities |
|---|---|---|
| Sun, Dec 13 | Team registration & topic selection | Finalize the topic, create the repository and README |
| Dec 14 – Dec 17 | Requirements & conceptual design | Confirm current gate rules with security staff, define business rules, draft the ERD |
| Fri, Dec 18 | Peer review | Review other teams' proposals, collect feedback on ours |
| Dec 18 – Dec 24 | Logical & physical design, core implementation | Normalize to 3NF, write the DDL and seed data, implement the entry/exit procedures, access codes and guest passes, write integrity and concurrency tests alongside each procedure, set up roles and grants, build the gate simulator and the Flask skeleton |
| Fri, Dec 25 | Design document submission | ERD, DDL scripts, task division |
| Dec 25 – Dec 26 | Finishing & performance | Finalize triggers and scheduled events, views and reports, indexing benchmarks (10k and 100k events), dashboard, demo rehearsal |
| Sun, Dec 27 | Final submission | Report (PDF), slides (PDF), final code on GitHub |
| Mon, Dec 28 | Final presentation | 10–15 minute demo: CRUD, gate scenarios, concurrency, reports, admin functions |

Stretch goals, only if the core is finished: 1M-event benchmark, partitioned gate events, automated data retention.
