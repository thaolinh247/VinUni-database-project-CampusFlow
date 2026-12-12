# 📌 VinUni CampusFlow Database

**A Centralized Multi-Gate Vehicle Access Management System for VinUniversity**

COMP3030 – Database and Database Systems · Final Group Project · Fall 2026

---

## 📄 Brief Description

VinUniversity currently operates two vehicle gates, and more gates may be opened in the future. A vehicle currently has to exit through the same gate it entered, so that nobody can take another person's vehicle. The rule exists because the gates do not share data. It is inconvenient for drivers and gives no support for lending a vehicle to someone else.

**CampusFlow** replaces this gate-bound control with **one centralized MySQL database shared by every gate**. Access control moves from the *gate* to the *data*: anyone with a valid authorization can take the vehicle out, through any gate.

Key ideas:

- **Vehicle-centered sessions.** Each visit to campus is a parking session. Entry opens a session and exit closes it, recording the gate and the time.
- **At most one active session per vehicle**, guaranteed at the database level even when several gates process the same vehicle at the same moment.
- **Owner-controlled access.** Each registered vehicle has one owner. The owner's card can always enter and exit. To let someone else drive the vehicle, the owner generates a **one-time code** on the website.
- **Temporary passes** for visitors, delivery drivers and unregistered vehicles.
- **Traffic analytics** by hour, day, month, gate, vehicle type and user type to support campus operations.

The campus already uses license plate recognition (LPR) cameras. This project does not integrate hardware: camera and card-reader input is **simulated** by a request simulator that calls the same stored procedures a real gate would.

> Parking slot allocation and capacity management are out of scope: the university does not limit parking slots, so the number of vehicles on campus is simply the number of active sessions.

---

## 🎯 Functional & Non-functional Requirements

### Functional Requirements

**Gate operations**

- FR1. Process entry requests: identify the vehicle by its plate, then accept the owner's card, a valid entry code, or a temporary pass.
- FR2. Validate entry against the blacklist, permit or pass validity, and access policies by user type, vehicle type, gate and time window (including windows that cross midnight).
- FR3. Reject an entry if the vehicle already has an active session, and raise an alert.
- FR4. Process exit requests through **any active gate**, accepting the owner's card, a valid code bound to the session, or the session's temporary pass.
- FR5. Let guards perform a manual override for exceptions (misread plates, mismatched credentials), with every action audited.
- FR6. Handle retried requests idempotently using a unique `request_id`.

**One-time codes and temporary passes**

- FR7. Let vehicle owners generate an **entry code** (reusable for the exit of the session it opens) or an **exit code** (for a vehicle already on campus).
- FR8. Keep at most one valid code per session: generating a new code revokes the previous one.
- FR9. Let guards issue temporary passes to visitors, delivery drivers and unregistered vehicles, each with an expiry time.

**Entity management (web)**

- FR10. CRUD for persons, vehicles, permits, gates, access policies and the blacklist, with search, filtering and sorting, using parameterized SQL.
- FR11. Let owners view their vehicle's entry/exit history and manage their codes.

**Monitoring and analytics**

- FR12. Show the current number of vehicles on campus, by vehicle type and visit type.
- FR13. Detect overstays and expired passes automatically, and raise each alert only once per session.
- FR14. Provide daily, monthly and yearly traffic statistics by gate, vehicle type and user type, using `GROUP BY` and window functions.
- FR15. Provide reports on peak hours, average dwell time, cross-gate exits and delivery traffic.

**Authentication**

- FR16. Role-based login to the website for Guard, Vehicle Owner, Admin and Analyst.

### Non-functional Requirements

- **Consistency:** each vehicle has at most one active session, enforced by a `UNIQUE` constraint on a generated column plus row locking (`SELECT ... FOR UPDATE`) with a fixed lock order.
- **Concurrency:** different vehicles are processed in parallel at different gates without unnecessary contention; requests for the same vehicle are serialized.
- **Integrity:** primary keys, foreign keys and `CHECK` constraints (e.g. exit time ≥ entry time; exactly one authorization source per session); schema normalized to 3NF.
- **Security:**
  - MySQL accounts with least-privilege grants per role.
  - Procedures run with `SQL SECURITY DEFINER`.
  - Prepared statements to prevent SQL injection.
  - Passwords and codes hashed with MySQL functions (`SHA2` with salt).
  - License plates stored as HMAC, encrypted value and masked value, never as raw text.
- **Auditability:** every gate request is logged, including rejected ones. Logs are append-only and protected by triggers, and administrative changes are recorded in audit logs.
- **Performance:** indexes chosen from the query workload and measured with `EXPLAIN` / `EXPLAIN ANALYZE` before and after, at 10k and 1M gate events.
- **Scalability:** supports N gates; a new gate can be opened without changing the schema.
- **Reproducibility:** the whole system can be rebuilt from the SQL scripts and seed data in this repository.

---

## 🧱 Planned Core Entities

| Entity | Description | Key attributes (preliminary) |
|---|---|---|
| `person_types` | User categories: student, AI Thực Chiến trainee, faculty/staff, visitor | `person_type_id`, `name` |
| `persons` | Registered users | `person_id`, `person_type_id`, `full_name`, `email`, `phone_enc` |
| `vehicle_types` | Vehicle categories: motorcycle, car | `vehicle_type_id`, `name` |
| `vehicles` | Vehicles, each with at most one owner | `vehicle_id`, `vehicle_type_id`, `owner_person_id`, `plate_hmac`, `plate_enc`, `plate_masked` |
| `permits` | Owner's access right for a vehicle | `permit_id`, `person_id`, `vehicle_id`, `valid_from`, `valid_until`, `status` |
| `credentials` | Cards and one-time codes | `credential_id`, `person_id`, `vehicle_id`, `credential_type` (`CARD` / `ONE_TIME_CODE`), `code_hash`, `expires_at`, `used_at`, `session_id` |
| `gates` | Campus gates | `gate_id`, `gate_name`, `direction`, `status` |
| `access_policies` | Configurable access rules | `policy_id`, `person_type_id`, `vehicle_type_id`, `gate_id`, `time_from`, `time_to`, `action`, `priority`, `max_dwell_minutes` |
| `guest_passes` | Temporary passes | `guest_pass_id`, `vehicle_id`, `visit_type`, `issued_by`, `valid_until`, `status` |
| `parking_sessions` | Vehicle visits to campus | `session_id`, `vehicle_id`, `person_id`, `permit_id`, `guest_pass_id`, `entry_gate_id`, `exit_gate_id`, `entry_time`, `exit_time`, `open_flag` (generated) |
| `gate_events` | Log of every gate request | `event_id`, `request_id`, `gate_id`, `vehicle_id`, `session_id`, `credential_id`, `direction`, `result`, `reject_reason`, `event_time` |
| `alerts` | Anomalies: duplicate entry, exit without a session, overstay, etc. | `alert_id`, `session_id`, `alert_type`, `created_at`, `resolved_at` |
| `blacklist` | Restricted vehicles | `blacklist_id`, `vehicle_id`, `reason`, `valid_from`, `valid_until` |
| `audit_logs` | Administrative data changes | `audit_id`, `table_name`, `record_id`, `action`, `old_value`, `new_value`, `changed_by`, `changed_at` |
| `app_users` | Website accounts | `user_id`, `person_id`, `username`, `password_hash`, `salt`, `role` |

Relationships (summary):

- A person owns 0..N vehicles, and a vehicle has 0..1 owner (vehicles under a temporary pass have none).
- A vehicle has 0..N sessions, of which at most one is open.
- Each session is authorized by exactly one permit **or** one guest pass.
- Each session has one entry gate and 0..1 exit gate.
- Each gate event references a gate and, when identified, a vehicle and a session.

---

## 🔧 Tech Stack

| Layer | Technology |
|---|---|
| Database | MySQL 8.4 LTS (≥ 8.0.18 required for `CHECK` constraints and `EXPLAIN ANALYZE`), InnoDB, event scheduler |
| Database tools | MySQL Workbench, MySQL CLI |
| Backend | Python 3 + Flask, `mysql-connector-python` (prepared statements) |
| Frontend | HTML, CSS, JavaScript, Bootstrap, Chart.js |
| Gate simulator & tests | Python scripts (multi-threaded concurrent requests) |
| Version control | Git + GitHub |

---

## 👥 Team Members and Roles

| Member | Role | Responsibilities |
|---|---|---|
| _TBD_ | Team Lead & Database Architect | Requirements, ERD, normalization, DDL, entry/exit stored procedures |
| _TBD_ | Security & Testing | MySQL roles and grants, hashing and encryption, triggers, integrity and concurrency tests |
| _TBD_ | Analytics & Performance | Views, window-function reports, indexing, `EXPLAIN` benchmarks, synthetic data |
| _TBD_ | Web Developer | Flask backend, role-based login, CRUD pages, dashboard, gate simulator |

---

## 📅 Project Timeline

| Date | Milestone | Planned activities |
|---|---|---|
| Sun, Dec 13 | Team registration & topic selection | Finalize the topic, create the repository and README |
| Dec 14 – Dec 17 | Requirements & conceptual design | Confirm current gate rules with security staff, define business rules, draft the ERD |
| Fri, Dec 18 | Peer review | Review other teams' proposals, collect feedback on ours |
| Dec 18 – Dec 24 | Logical & physical design, core implementation | Normalize to 3NF, write the DDL and seed data, implement the entry/exit procedures, codes and temporary passes, set up the Flask skeleton |
| Fri, Dec 25 | Design document submission | ERD, DDL scripts, task division |
| Dec 25 – Dec 26 | Security, testing, analytics & performance | Roles and grants, triggers, events, views, indexing benchmarks, concurrency tests, finish the website |
| Sun, Dec 27 | Final submission | Report (PDF), slides (PDF), final code on GitHub |
| Mon, Dec 28 | Final presentation | 10–15 minute demo: CRUD, gate scenarios, concurrency, reports, admin functions |
