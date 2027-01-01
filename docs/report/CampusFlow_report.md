---
course: COMP3030 – Database and Database Systems
kind: Final Project Report
title: CampusFlow: A Centralized Multi-Gate Vehicle Access Management System for VinUniversity
instructor: Prof. Le Duy Dung
member: Nguyen Minh Quyen, V202502105
member: Huynh Le Hoang Ngoc, V202502957
member: Le Hai Ngoc, V202502204
member: Pham Thao Linh, V202502127
date: Hanoi, January 2027
---

## 1. Introduction and Requirements

### 1.1 Problem and solution

In our daily use, VinUniversity operates two vehicle gates; its campus map marks five. A vehicle must leave through the gate it entered, which suggests that the gates do not share data. This is our own observation, not a confirmed rule. This is inconvenient for drivers, and an owner cannot easily lend a vehicle to someone else.

CampusFlow replaces this rule with one MySQL database shared by every gate. Authorization is attached to the vehicle and its current parking session, not to a gate. A vehicle can leave through any active gate with the owner’s **card**, a short-lived single-use **access code** that the owner creates for another driver, or a **guest pass** issued by a guard.

Sharing the data creates the central technical problem of the project: two gates may act on the same vehicle at the same instant, and the database must still hold exactly one correct state (Section 3.3).

A university notice also introduces parking rules from 4 January 2027. The system therefore records parking areas, advance registrations of long stays, and violations with their fees.

The project does not cover camera or card-reader hardware (a simulator calls the same stored procedures instead), or the allocation and capacity of parking slots. The platform is MySQL 8.4 LTS with Python Flask.

### 1.2 Requirements

The system serves four roles: guard, vehicle owner, administrator and analyst.

| Group | Functional requirements |
|--|--------|
| Gate operations | Identify a vehicle by plate and accept a card, code or guest pass; check bans, validity and access policies; reject a duplicate entry and raise an alert; allow exit through any gate; let a guard override with a reason; process a retried request once |
| Codes and passes | Owners issue ENTRY and EXIT codes, one outstanding code per vehicle, valid for one hour; guards issue guest passes with an expiry time, and cancel unused ones |
| Management | Create and search people, vehicles, permits, policies, gates and bans; update or deactivate them where the business rules allow; owners view their history |
| Parking policy | Guards record parking areas, long-stay registrations and improper parking; the system records unregistered stays over 24 hours; campus taxis must be electric to enter |
| Monitoring and analytics | Vehicles on campus, overstays and expired passes; daily, monthly and yearly statistics; peak hours, dwell time, cross-gate exits and deliveries |
| Authentication | Role-based login |

| Non-functional requirement | Target |
|---|--------|
| Consistency and concurrency | The invariants of Table 1 hold even when gates race; different vehicles are processed in parallel |
| Security | Least privilege per role; no complete licence plate, card identifier, access code or password is stored in plain text |
| Auditability | Gate requests, administrative changes and parking records are logged, and the logs are append-only |
| Performance | Reports are measured before and after indexing at 10,000 and 100,000 gate events |
| Reproducibility | The whole system can be rebuilt from scripts |

### 1.3 Main business rules

- **Permits.** Only a vehicle’s owner holds a permit; other drivers use an access code.
- **Ownership.** Once assigned, the owner of a vehicle record never changes; only a guest vehicle without an owner can be given one. A sale retires the record and creates a new one, so the previous owner’s history is preserved.
- **Bans.** A ban follows the plate. It is stored for one vehicle record, but every check looks for bans on any record with the same plate digest, so a sale does not remove it. A ban blocks entry, even by guard override, but never exit.
- **Policies.** Policies are checked at entry only. The highest priority wins, then DENY before ALLOW, then the more specific policy. If no policy matches, entry is allowed.
- **Expiry on campus.** A permit or pass that expires during a visit does not trap the vehicle. A suspended or revoked one blocks exit until a guard overrides.
- **Long stays.** For entries from 4 January 2027, a stay over 24 hours must be registered in advance. Each started 24-hour period beyond the limit, or beyond the registered exit, adds a fee of VND 120,000 for a car or VND 50,000 for a motorbike. The vehicle of a resident student is exempt while it is recorded in the dormitory lot.

## 2. Database Design

### 2.1 Entity-relationship model

The model has 21 entity types and 45 relationship types: a core of 17 entity types, and four added for the parking policy. The **parking session** is the central entity: it links a vehicle, the credential that authorized it, and the lanes it used. The exit lane may belong to a different gate, which is the case the current gates do not support. Appendix B shows every attribute and relationship.

| Group | Tables | Purpose |
|---|-----|-----|
| People and accounts | `person_types`, `persons`, `app_users` | Registered people and their web accounts |
| Vehicles and credentials | `vehicle_types`, `vehicles`, `permits`, `cards`, `access_codes` | Vehicles and what authorizes them |
| Gates and rules | `gates`, `gate_lanes`, `access_policies` | Gates, one-way lanes and entry rules |
| Guests and restrictions | `guest_passes`, `blacklist` | Visitors, deliveries and banned plates |
| Gate activity | `parking_sessions`, `gate_events` | One row per visit; one row per gate request |
| Monitoring | `alerts`, `audit_logs` | Anomalies and administrative changes |
| Parking policy | `parking_areas`, `parking_registrations`, `parking_area_assignments`, `parking_violations` | Areas, long-stay registrations, where each vehicle parked, and fees |

<img src="figures/fig1_erd_overview.png" width="430" alt="erd overview">

*Figure 1. ERD overview: all 21 entity types and 30 of the 45 relationships, in crow’s foot notation.*

Three decisions shaped the design. Cards and access codes are separate tables, because a card belongs to a person for years and a code belongs to a vehicle for one hour. The gate of a session is derived through its lane, so a request in the wrong direction can be detected. A session keeps the person type and time limit in force when it began, so later changes do not rewrite old statistics.

### 2.2 Normalization

We analysed all 21 relations against the functional dependencies that follow from the business rules. All attributes are atomic (1NF). The analysis covers base attributes only: generated columns are derived from the same row and exist to enforce constraints. Historical values fixed at the time a row is created, such as `expires_at` in `access_codes`, `notice_deadline_at` in `parking_registrations`, and `fee_vnd` in `parking_violations`, are not treated as functional dependencies on current rules, because a later change to the code lifetime, the working-day rule, or the fee schedule must not alter existing records. Eighteen relations are in BCNF [1]; Appendix C lists the candidate keys and normal form of each. Three relations remain below 3NF:

| Relation | Dependency that breaks 3NF | Why it is kept |
|---------|----------|---------------|
| `vehicles` | `plate_hmac` -> `plate_enc`, `plate_masked`, `vehicle_type_id` | A plate repeats only after a sale. In the current design a gate request finds and locks one vehicle row; a separate plate table would remove this repetition but add a lookup, and possibly a lock, to that path |
| `parking_area_assignments`, `parking_violations` | `session_id` -> `vehicle_id` | The vehicle of a record is found without joining the sessions. A composite foreign key to `parking_sessions` rejects a wrong copy |

`vehicles` and `parking_area_assignments` are in 2NF: their dependencies are transitive. In `parking_violations`, `session_id` is a proper subset of the candidate key {`session_id`, `violation_type`, `period_no`} and determines the non-prime attribute `vehicle_id`. This partial dependency violates 2NF, so the relation is only in 1NF. We keep the copy on purpose: violations can be listed with their vehicle without joining `parking_sessions`, and the composite foreign key rejects any pair that does not match the session. `fee_fund` holds a single constant value, enforced by a CHECK constraint.

The dependency in `vehicles` holds although each AES-GCM encryption gives a different ciphertext. A second record for a plate is created only by a sale, and `sp_transfer_vehicle` copies the ciphertext, the masked plate and the vehicle type from the old record.

Some values are also stored where a rule needs them. For example, a session stores `vehicle_id` because the key that enforces invariant I1 uses it. Composite foreign keys keep this copy consistent with the permit, pass or code.

### 2.3 Keys and constraints

The schema declares 21 primary keys, 46 foreign keys, 28 unique keys and 31 CHECK constraints. (`alerts` has two foreign keys to `gate_events`, drawn as one of the 45 relationships.) The most important technique enforces “at most one” through a generated column [2]. A unique index accepts any number of NULLs, so a column that is 1 while a session is open and NULL otherwise restricts only the open sessions:

```
CREATE TABLE parking_sessions (
  -- other columns omitted
  open_flag TINYINT GENERATED ALWAYS AS (IF(exit_time IS NULL, 1, NULL)) STORED,
  UNIQUE KEY uq_sessions_one_open (vehicle_id, open_flag),
  CONSTRAINT ck_sessions_one_authorization
    CHECK ((permit_id IS NULL) <> (guest_pass_id IS NULL))
);
```

| Invariant | Mechanism |
|--------|--------|
| I1. A vehicle has at most one open session | `UNIQUE (vehicle_id, open_flag)` |
| I2. A session is authorized by exactly one permit or one guest pass | CHECK: permit XOR guest pass |
| I3. A vehicle has at most one outstanding code; codes and passes are single use | `UNIQUE (vehicle_id, valid_flag)`; UNIQUE on each code and pass reference |
| I4. A credential belongs to the session’s vehicle | Composite foreign keys; the owner’s card is checked in the gate procedures |
| I5. A request is processed at most once | `UNIQUE (request_id)` and a request fingerprint |
| I6. The gate and audit logs are append-only | Triggers reject UPDATE and DELETE |
| I7. An EXIT code closes only the session it was issued for | Closing a session revokes the outstanding EXIT code in the same transaction |
| I8. A vehicle has at most one unused long-stay registration; an overstay period is recorded once | `UNIQUE (pending_vehicle_id)`, a generated column; `UNIQUE (session_id, violation_type, period_no)` |

*Table 1. Invariants and their enforcement.*

I7 needs no session column in `access_codes`. An EXIT code can be issued only while the vehicle has an open session, a vehicle has at most one open session, and every exit revokes the outstanding EXIT code. Issuing a code and closing a session both lock the vehicle row first, so they cannot overlap. As a further check, a code older than the open session is refused.

## 3. Implementation

### 3.1 Database objects

| Object | Count | Purpose |
|---|-|---------|
| Views | 14 | Eleven guard views, with plates masked and telephone numbers encrypted; three analyst views without any person or vehicle identifier |
| Stored procedures | 31 | Entry, exit and override; codes and passes; registration, sale, permits and bans; alerts; owner pages; parking policy; login; seven internal procedures |
| Stored functions | 3 | Helpers for the procedures and triggers |
| Triggers | 64 | 34 write the audit log, 16 protect fixed columns and past records, 6 check integrity rules, 6 keep logs and area history append-only, 2 apply the long-stay rule at entry and exit |
| Scheduled events | 3 | Every minute, raise overstay and expired-pass alerts, revoke expired codes, and record unregistered long stays |

Every gate operation goes through a procedure, and so does every change to a permit, code, pass, session or vehicle owner. For example, `sp_transfer_vehicle` records a sale in one transaction: it checks that the vehicle is off campus and not banned, revokes its permits and code, retires the old row and inserts the row of the new owner.

### 3.2 How an entry is decided

`sp_entry` works in this order:

1. If the `request_id` was already processed, return the stored answer.
2. Start a transaction, read the time once, and lock the vehicle row. Then look for the `request_id` again.
3. Lock the open session, if any, and then the presented code or pass.
4. Check lane and gate, ban, known vehicle, no open session, credential, active owner, valid permit, electric-only rule for campus taxis, and access policy. The first failure becomes the reject reason.
5. If accepted, insert the session, mark the code as used and revoke any other ENTRY code. A trigger links the vehicle’s long-stay registration, if one matches.
6. In both cases, write one row to `gate_events`, raise an alert if needed, and commit.

A refused scan is a normal result, not an SQL error: the procedure returns `REJECTED` with a reason. A gate that lost its connection can safely send the same request again. If a `request_id` is reused with different content, a SHA-256 fingerprint detects it and the request is refused.

Two copies of one request can both pass step 1. The second then waits for the vehicle lock and finds the stored answer in step 2. If the two copies share no vehicle lock, for example because the plate is unknown, `UNIQUE (request_id)` stops the second insert, and the procedure rolls back and returns the stored answer.

Expiry is judged at the time read in step 2, before the wait for the lock. A code that was valid when its request began is therefore accepted, even if it expires while the request waits.

### 3.3 Two gates scanning at the same time

Suppose a vehicle is presented at two gates at once. If each gate first checks “is there an open session?” and then inserts one, both can see “no” and both can insert. Every gate request therefore first locks the row of the vehicle with `SELECT ... FOR UPDATE` [2].

<img src="figures/fig2_two_gates.png" width="599" alt="two gates">

*Figure 2. Two simultaneous entries of one vehicle.*

We reproduced this with two connections released at the same instant. One gate was accepted, and the other was rejected with `DUPLICATE_ENTRY` and an alert. When both gates then scanned the same EXIT code, exactly one exit was accepted.

- **Second line of defence.** Even without the lock, `UNIQUE (vehicle_id, open_flag)` would refuse the second session.
- **No global lock.** Requests for different vehicles can generally proceed at the same time, because each request locks only its own vehicle, session and credential.
- **Deadlocks.** Procedures lock in one order: vehicle → session → code, permit or pass. This reduces deadlocks but cannot exclude them, so the application repeats a call that fails with a deadlock or lock timeout, at most three attempts in all.

### 3.4 Recording long stays

A scheduled job checks every minute for vehicles that have stayed too long. A vehicle could still leave between its limit and the next run, so a trigger makes the same check when a session closes. Both call `sp_record_overstay`, so they judge a stay by the same rule. If both try to record the same period, the unique key of I8 keeps one row.

## 4. Security

### 4.1 Accounts and least privilege

There is one MySQL account per application role, plus one used only for login. The web server serves each request with the account of the logged-in user’s role and never uses a shared privileged account.

| Account | Allowed | Not allowed |
|--|-------|------|
| `cf_guard` | Gate, override, guest-pass, alert and parking procedures; eleven guard views | Read any table |
| `cf_owner` | Five owner procedures | Read any table or view |
| `cf_admin` | Admin procedures; read all tables except password hashes; insert reference data; update listed columns only, including a vehicle’s parking details and a relocation cost | Change a vehicle’s plate, owner or status directly; write permits, sessions, codes, passes, alerts or logs directly; change a recorded fee |
| `cf_analyst` | Three analyst views | Everything else |
| `cf_auth` | `sp_auth_lookup` | Everything else |

A MySQL account identifies a role, not a person. On every request the backend therefore sets `@app_user_id`, and each procedure that takes a user id refuses the call unless the two match. This stops a coding error from acting under another user’s id. It does not protect against a fully compromised backend.

### 4.2 Encryption and hashing

| Value | Stored as | Used for |
|---|-------|------|
| Web password | bcrypt hash | Login |
| Licence plate | HMAC-SHA256 digest, AES-256-GCM ciphertext, and masked text such as `30A-***45` | Lookup, recovery with the key, and display |
| Card identifier, access code | HMAC-SHA256 digest | Lookup at the gate |
| Telephone&nbsp;number | AES-256-GCM ciphertext | Contacting the driver; the guard page shows it only for cars on campus |

There are few possible plates, so an ordinary hash could be reversed by trying them all; an HMAC [4] cannot be tested without the key. AES-GCM [3] also detects a modified ciphertext. Keys are kept outside the database and the repository.

The assignment suggests MySQL encryption functions. We considered `AES_ENCRYPT()`, but the plain value and the key would then be sent inside the SQL statement, where they can appear in statement logs. MySQL also has no bcrypt function. We therefore encrypt in the application, and the database never receives these values in plain text.

### 4.3 Audit log and web protection

`gate_events` records every distinct request on a known lane, with its reason and any override. `audit_logs` records administrative and parking changes with the responsible user, the time, and the old and new values. Triggers reject direct UPDATE and DELETE statements on both, including those issued by root, as long as the triggers exist. They cannot stop an administrator who drops the triggers or truncates a table; no application account may do so.

Parking records follow the same idea. The history of assigned areas is append-only, the type, time and fee of a violation cannot be changed, and no violation or registration can be deleted. Fees raised by the scheduled job are logged under a system account.

Every query is parameterized: values are passed to the connector separately and are never joined into the SQL text by our code. Sort columns are looked up in a fixed list. Even if an injection succeeded, it would run with the limited privileges of one role. The application also escapes user text, refuses a POST request whose `Origin` header (or `Referer`, if `Origin` is absent) names another host, and checks on every request that the account is still active.

## 5. Performance Tuning

### 5.1 Indexes

Gate requests look up single rows, and the keys of the schema already serve them. Reports read many rows. Before tuning, every report for a date range scanned a whole table. We added four indexes:

| Index | Serves |
|------------|--------|
| `parking_sessions (entry_time)` | Peak hours, dwell time, cross-gate exits, daily traffic |
| `parking_sessions (exit_time)` | Daily traffic; vehicles on campus (`exit_time IS NULL`) |
| `gate_events (event_time)` | Rejected scans |
| `parking_sessions (applied_person_type_id, entry_time)` | Reports by person type |

A fifth index, `ix_audit_record_action_time` on `audit_logs (table_name, record_id, action, changed_at, audit_id)`, was added later, when the direction of a lane became editable. The view behind Q7 (`v_an_events`) must now find the direction that was in force at the time of each event, and changes of direction are recorded in `audit_logs`. We measured this revised view in a separate benchmark. At 100,000 events, Q7 read 633,614 rows (246.0 ms) with the first four indexes and 9,658 rows (11.2 ms) with the fifth. At 10,000 events, Q7 fell from 69,952 rows (27.0 ms) to 980 rows (1.2 ms). These figures are not comparable with Q7 in Table 2, which was measured with the earlier view on a different machine.

### 5.2 Results

Measurements use MySQL 8.4.2 and synthetic histories covering twelve months, on one virtual machine with 2 virtual CPUs and 7 GB of RAM. “Rows read” is the sum of MySQL’s `Handler_read` counters. It measures the work of the storage engine, so one row can be counted more than once; times are the median of three `EXPLAIN ANALYZE` executions. All measurements in this section were taken before the parking-policy extension; the report queries and their indexes have not changed since.

| Query | Rows read before | Rows read after | Change | ms before | ms after |
|------------|------:|-----:|---:|----:|----:|
| Q1 Daily traffic, one month | 134,982 | 49,448 | −63% | 81.0 | 63.2 |
| Q2 Monthly traffic, all data | 449,110 | 520,743 | +16% | 597 | 497 |
| Q3 Peak hours, one month | 63,653 | 20,893 | −67% | 47.1 | 21.5 |
| Q4 Dwell time, one month | 63,642 | 20,882 | −67% | 44.2 | 32.8 |
| Q5 Cross-gate exits, one month | 54,184 | 11,335 | −79% | 23.6 | 18.0 |
| Q6 Vehicles on campus now | 47,682 | 248 | −99% | 13.6 | 0.4 |
| Q7 Rejected scans, one month | 100,770 | 8,814 | −91% | 48.6 | 13.7 |
| Q8 Open alerts | 608 | 608 | 0% | 0.5 | 0.6 |

*Table 2. 100,000 gate events, before and after the first four indexes. Appendix D gives the results for 10,000 events.*

For Q6, the access to `parking_sessions` changed from a full scan to an index lookup:

```
Before:  Filter: (s.exit_time is null)           (actual rows=49)
           Table scan on s                       (actual rows=47500)

After:   Index lookup on s using ix_sessions_exit_time (exit_time=NULL)
                                                 (actual rows=49)
```

For Q7 with the revised view, the fifth index replaced a full scan of `audit_logs`, repeated 389 times, with an index lookup:

```
Before (four indexes):
  -> Table scan on a  (cost=160 rows=1602) (actual time=0.00157..0.517 rows=1602 loops=389)

After (five indexes):
  -> Index lookup on a using ix_audit_record_action_time
       (table_name='gate_lanes', record_id=e.lane_id, action='UPDATE'),
       with index condition: (a.changed_at >= e.event_time)
     (cost=0.283 rows=1) (actual time=0.00149..0.00149 rows=0 loops=389)
```

- **Selective queries gain most.** Only 49 of 47,500 sessions are open, so Q6 reads 99% fewer rows. At 10,000 events the pattern is the same: Q6 falls from 4,781 to 31 rows.
- **Q2 is not helped.** It reads the whole history, so no index on a date can reduce its work. We do not credit the indexes with its shorter time.
- **Q1 depends on the optimizer.** In two of eight rebuilds MySQL chose another plan and read 88,545 rows after indexing.

### 5.3 Cost and load

With the four indexes, the gate simulator processed 411, 444 and 430 requests per second (mean 428) in three runs, against 453, 420 and 471 (mean 448) without them. The ranges overlap, so we cannot separate this difference from noise. With 32 clients sending without pause, far more than two gates produce, 99% of the calls finished within 0.15 s.

We considered partitioning `gate_events` by month and rejected it. MySQL does not allow foreign keys on a partitioned InnoDB table [2], and `request_id` alone could no longer be unique, which I5 needs.

## 6. Web Application

### 6.1 Application Overview

The web application uses Python Flask, Bootstrap and Chart.js. All users sign in through one login form and receive an interface for their role. Users who open a page outside their role are denied access. At entry, access policies are evaluated as one part of the authorization decision. Entry and exit also depend on the relevant vehicle, credential and session rules; access policies do not govern exits. The campus parking policy separately covers parking areas, stay limits and parking violations.

### 6.2 Role-Based Interfaces

#### 6.2.1 Administrator

Administrators use an operations dashboard and manage people, vehicles, permits, gates and lanes, access policies and the blacklist. Vehicle ownership can be assigned to an unowned vehicle; recording a sale is a separate operation that transfers ownership and retires the former vehicle record. Access-policy rule fields cannot be edited after creation. An administrator creates a replacement policy and deactivates the old one. Parking records are described in Section 6.3.

| Entity | Create | Read | Update | Delete or deactivate |
|--|--|--|--|--|
| People | Yes | Search, filter, sort | Details and status | Deactivate |
| Vehicles | Register | Search, filter, sort | Owner and parking attributes | Retire when sold |
| Permits | Issue | Search, filter, sort | Suspend or reactivate | Revoke |
| Gates and lanes | Yes | List by gate | Rename a lane or change direction | Deactivate a lane |
| Gate access policies | Yes | Filter, sort | Create a replacement | Deactivate; delete if unused |
| Blacklist | Add a ban | Search, filter, sort | End a ban | Delete before it starts |

*Table 3. Entity management on the web.*

<img src="figures/fig3_people.png" width="520" alt="people">

*Figure 3. People: search, filter, add and edit.*

<img src="figures/fig3a_admin_parking_operations.png" width="520" alt="admin parking operations">

*Figure 4. Administrator parking operations. The violation ledger is empty because the policy starts on 4 January 2027.*

#### 6.2.2 Guard

The guard selects a lane and enters the vehicle plate and, where applicable, a card or access code. The page displays the gate decision and refusal reason. A guard can request a manual override by entering a reason. The page also supports guest-pass issuance and cancellation, session monitoring, and alert resolution. Its parking controls are summarized in Section 6.3.

<img src="figures/fig4_guard.png" width="520" alt="guard">

*Figure 5. Guard page after a second scan of a vehicle that is already on campus.*

#### 6.2.3 Vehicle Owner

Owners view their registered vehicles and permit status, create access codes for another driver, and cancel unused codes. A newly created code is shown once as text and as a QR image. Owners can review visit history and filter it by date.

<img src="figures/fig4a_owner_access_codes.png" width="520" alt="vehicle owner access codes">

*Figure 6. A new access code, shown once to the vehicle owner as text and as a QR image.*

#### 6.2.4 Analyst

Analysts use a traffic dashboard with 7-, 14-, 30- and 90-day ranges and a gate filter. It presents charts, summary values and supporting tables. Analysts can export the daily traffic table as a CSV file. Section 7 describes the analytics in detail.

### 6.3 Campus Parking Policy

The Campus Parking Policy page is available to all four roles and states that the policy takes effect on 4 January 2027. It describes designated areas, a 24-hour stay limit, advance registration, EV parking rules, safety requirements and violation fees. This policy is separate from the gate access policies managed by the administrator.

<h4 style="page-break-after: avoid; break-after: avoid;">6.3.1 Vehicle Classification and Parking Areas</h4>

Administrators record whether a vehicle is electric, its campus-service category, and battery and charger details when known. Battery and compatible-charger fields are optional; blank values remain unknown, and the system does not verify physical charger compatibility. The policy requires campus taxis, motorbike taxis and ride-hailing vehicles to be electric.

Designated areas are classified for cars, motorcycles, EVs, EV charging and dormitory parking. A guard assigns an open parking session to an area. The procedure checks vehicle type for car and motorcycle areas, electric status for EV and charging areas, and verified resident-student status for dormitory parking.

#### 6.3.2 Long-Stay Registration

A stay planned to exceed 24 hours must be registered by a guard at a security gate at least one working day before the 24-hour limit. The guard records the vehicle and expected entry and exit times. A matching registration can be linked to the resulting gate session. Administrators can review registrations and their notice deadlines. A verified resident-student vehicle is exempt from the 24-hour limit while recorded in the dormitory parking area.

<img src="figures/fig4b_guard_parking_operations.png" width="520" alt="guard parking operations">

*Figure 7. Guard parking operations: long-stay registration and session parking actions.*

#### 6.3.3 Violations and Enforcement

A guard manually reports improper parking against an open session and records its details. An overstay violation can arise after the standard 24-hour limit or a linked registration's expected exit time, whichever is later. The scheduled job records overstays for vehicles still on campus, and an exit-time trigger records qualifying overstays when a vehicle leaves before the next job run. Each started 24-hour period after the applicable limit is recorded as a violation. Without a registration, a stay of exactly 24 hours is not charged, a longer one counts as one period, and the second period starts at exactly 48 hours. The fee is VND 120,000 for a car and VND 50,000 for a motorcycle per violation; fees are assigned to the Student Support Fund.

<p style="break-inside: avoid;">The guard can record that the owner was notified. This is a notice record, not an automated message. An administrator can record relocation time and cost after the notice. The interface records these events and costs; it does not process payment or control physical enforcement.</p>

## 7. Analytics and Reporting

Thirteen report statements read the three analyst views. They cover daily, monthly and yearly traffic, vehicles on campus, peak hours, dwell time and overstays, cross-gate exits, deliveries, rejected scans and alerts. They use `GROUP BY`, common table expressions and window functions. The monthly report shows all three:

```
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate FROM v_an_sessions WHERE exit_time IS NOT NULL
), monthly AS (
  SELECT YEAR(t) AS stat_year, MONTH(t) AS stat_month, gate, COUNT(*) AS total
  FROM traffic GROUP BY stat_year, stat_month, gate
)
SELECT stat_year, stat_month, gate, total,
       ROUND(100 * (total - LAG(total) OVER w) / LAG(total) OVER w, 1) AS change_pct,
       SUM(total) OVER (PARTITION BY gate, stat_year ORDER BY stat_month) AS running_total
FROM monthly
WINDOW w AS (PARTITION BY gate ORDER BY stat_year, stat_month)
ORDER BY stat_year, stat_month, gate;
```

`LAG()` compares a month with the previous month that has traffic at the same gate. Every month in our data has traffic; a month without any would not appear as zero.

The administrator dashboard shows the current state of the campus. The analyst dashboard covers 7, 14, 30 or 90 days, can be limited to one gate, and exports CSV. All data shown is synthetic.

<img src="figures/fig5_analyst.png" width="311" alt="analyst">

*Figure 8. Analyst dashboard, last 14 days.*

We use ordinary views, because MySQL has no built-in materialized views and a summary table would need extra work to stay correct. The slowest measured report takes about 0.5 s at 100,000 events.

## 8. Testing

One script, `run_all_tests.sh`, rebuilds the database, runs thirteen automated suites and a gate simulation, and stops at the first failure. **All 294 checks passed** on MySQL 8.4.2, 8.0.46 and 9.5.0 (31 December 2026, commit `aeb144c`). Fourteen further checks of the setup scripts need no database.

| Area | Scope | Checks |
|----|----------------|--:|
| Constraints | 79 SQL statements, 37 of them invalid writes that must be rejected | 79 |
| Procedures | Normal flows, rejections, time-dependent behaviour, jobs, administration, guest passes, parking policy | 94 |
| Concurrency | Races on the tables and through the procedures | 22 |
| Security | Audit log, privileges, caller identity, owner isolation, encryption | 60 |
| Web application | Login, roles, forms, lists, dashboards, connections and retry | 39 |
| **Total** |  | **294** |

*Table 4. Test results by area.*

An invalid write must fail with the expected error number **and** the expected constraint name, so a test cannot pass for the wrong reason. In the concurrency tests all threads are released at the same instant, and the invariants are then checked across the whole database:

| Scenario | Result |
|--------|-------|
| Two gates admit the same vehicle | Exactly one session |
| Two gates scan the same EXIT code | Exactly one exit |
| The same request arrives twice at once | One log row, one answer |
| The owner exits by card while a friend scans the code | One exit; the code is used or revoked, never both |
| A vehicle is sold while it enters | Never an open session on a retired record |
| A guest pass is cancelled while the vehicle enters | Cancelled or used, never both |
| A vehicle exceeds 24 hours and leaves before the next scheduled check | The violation is recorded once |

Separately from these 294 checks, `check_reports.py` recomputes all 13 reports from the base tables. All 13 match at 10,000 and at 100,000 events.

Tests are evidence, not proof. All data is synthetic, no real camera or card reader was used, and client and server ran on one machine.

## 9. Conclusion

### 9.1 Results and limitations

A shared database can replace the rule that a vehicle must leave through the gate it entered. The main lesson is that the most important rules belong in the database: a unique key guarantees one open session per vehicle, whatever the application does, and privileges limit the damage of a mistake in the web code.

The system still has limits:

- Cards and web accounts have no administration page and are created by script.
- The rule that keeps one OUT lane open is checked in the web application, not in the database.
- Guest vehicles are recognised by plate only, so a guard must check the driver.
- If a vehicle leaves without being recorded, a guard must close the old session.
- Login has no limit on failed attempts, and the HMAC keys cannot be changed without recomputing every digest.
- All gates depend on one database. If it is unreachable, guards need a manual procedure.
- Parking areas and improper parking are known only if a guard records them. The system records fees but does not collect them.
- The registration deadline skips weekends but not public holidays, because the notice does not define them.
- Gate names, closing hours and the 30-minute delivery limit are our assumptions.

Future work includes real cameras and card readers, a QR code for each guest pass, a limit on failed logins, and a replica for reports and failover.

### 9.2 Reviews and revisions

**Peer review.** Another team reviewed our proposal. They liked the unique key on a generated column, and raised five points:

| Comment | Our response |
|-------|---------|
| Use `AES_ENCRYPT()` for the plate and telephone columns | Not adopted: the key and the plain value would be sent inside SQL statements. Encryption stays in the application (Section 4.2), and the README now says where it happens |
| The owner is stored in both `vehicles` and `permits`, and the two could differ | Adopted: `permits.person_id` was removed. The permit holder is always the owner of the vehicle |
| One `used_at` column cannot show when a code used for both entry and exit stops being valid | Adopted: the single visit code became separate ENTRY and EXIT codes, each used once within one hour. An EXIT code is created during the visit, so a long stay is not a problem |
| The scope is large; leave access policies and the code lock-out for later | Partly adopted: the lock-out was removed. Access policies were kept, because night closing and the delivery time limit depend on them |
| Has campus security confirmed the same-gate rule? | No. The README and Section 1.1 now describe it as our own observation |

**Our own reviews.** After the first version of the schema and procedures (20 December), we reviewed the design and the code in several rounds. The commit history records the changes.

| Date | Problem found | Change made |
|--|-------------|---------|
| 22&nbsp;Dec | A reused `request_id` returned the answer of another vehicle’s request | Added the request fingerprint |
| 22&nbsp;Dec | A sale and a registration of the same plate could deadlock | Every procedure locks the vehicle row first |
| 22&nbsp;Dec | The vehicle of an inactive owner could still enter with a code or an override | Rejected with `OWNER_INACTIVE` |
| 23&nbsp;Dec | Locking a code after repeated failed scans let anyone disable a valid code | Removed the lock-out; a random 128-bit token cannot be guessed in practice |
| 24&nbsp;Dec | An owner could be assigned to a vehicle whose plate was banned | The procedure refuses while the ban is active |
| 27&nbsp;Dec | The report results had no independent check | Added `check_reports.py`, which recomputes them from the base tables |
| 29&nbsp;Dec | The check before closing an OUT lane ignored other exits at the same gate and did not test whether a gate was active | It now looks for any other open OUT lane at an active gate |
| 31&nbsp;Dec | A vehicle that left between two runs of the overstay job was not recorded | A trigger makes the same check at exit |
| 31&nbsp;Dec | An unused long-stay registration blocked every later one for that vehicle | Filing again replaces its dates; the audit log keeps the old ones |

### 9.3 Task division

| Member | Role | Responsibilities | Report sections |
|---|---|---------|--|
| Nguyen Minh Quyen | Database Architect | Requirements, ERD, normalization, DDL; procedures for gates, codes, passes, permits and sales; constraint, procedure and concurrency tests | 1, 2, 3, 9, Appendices |
| Huynh Le Hoang Ngoc | Security and Testing | Accounts, privileges, views, audit triggers, encryption; registration, ban and alert procedures; scheduled jobs; gate simulator, security and parking-policy tests; guard pages (with Le Hai Ngoc) | 4, 5, 8 |
| Le Hai Ngoc | Web Developer | Flask application and login; administration and owner pages; dashboards; parking-policy extension | 6 |
| Pham Thao Linh | Analytics and Performance | Synthetic histories; reports; index selection and benchmarks; dashboard charts | 7 |

## References

1. A. Silberschatz, H. F. Korth, S. Sudarshan. *Database System Concepts*, 7th ed. McGraw-Hill, 2019.
2. Oracle. *MySQL 8.4 Reference Manual*: Locking Reads; InnoDB Error Handling; CREATE TABLE and Generated Columns; Restrictions and Limitations on Partitioning.
3. M. Dworkin. *Recommendation for Block Cipher Modes of Operation: Galois/Counter Mode (GCM) and GMAC*. NIST SP 800-38D, 2007.
4. H. Krawczyk, M. Bellare, R. Canetti. *HMAC: Keyed-Hashing for Message Authentication*. RFC 2104, 1997.

## Appendix A. How to Reproduce

**Source code:** <https://github.com/thaolinh247/VinUni-database-project-CampusFlow>

The project needs MySQL 8.4 LTS (8.0.18 or later), the `mysql` client on the PATH, and Python 3. The server must run in campus time (`time_zone = '+07:00'`) with the event scheduler on, which is the default. `setup_demo.py` creates the keys, the database, the accounts, twelve months of synthetic traffic and the demonstration data. The application then runs at <http://127.0.0.1:5000>. The README describes the manual steps and the benchmark.

```
git clone https://github.com/thaolinh247/VinUni-database-project-CampusFlow.git
cd VinUni-database-project-CampusFlow
pip install -r requirements.txt
python3 setup_demo.py
python3 app/web.py
```

Log in as `demo.admin`, `demo.guard`, `demo.owner1` or `demo.analyst`. The setup script writes their shared password to `.env` as `CF_DEMO_PASSWORD`.

The test script, `bash sql/run_all_tests.sh`, deletes and rebuilds the database, so run it only on a development server. Afterwards, `python3 setup_demo.py --reset` loads the demonstration data again.

## Appendix B. Detailed ERD

A dashed box stands for a table whose attributes appear in another diagram. A question mark after a type marks a nullable column. The full DDL is in `sql/schema.sql` (17 core tables) and `sql/parking_policy_manifest.py` (parking policy).

<img src="figures/figB1_people_vehicles.png" width="530" alt="people vehicles">

*Figure B1. People, accounts, cards and vehicles.*

<img src="figures/figB2_permits_codes_passes.png" width="616" alt="permits codes passes">

*Figure B2. Permits, access codes, guest passes and bans.*

<img src="figures/figB3_gates_sessions.png" width="440" alt="gates sessions">

*Figure B3. Gates, lanes, policies and parking sessions.*

<img src="figures/figB4_events_audit.png" width="616" alt="events audit">

*Figure B4. Gate events, alerts and audit log.*

<img src="figures/figB5_parking_policy.png" width="616" alt="parking policy">

*Figure B5. Parking areas, long-stay registrations, area assignments and violations.*

## Appendix C. Candidate Keys and Normal Forms

The functional dependencies come from the business rules and from the procedures that write each attribute. A dependency is listed only if its determinant is not a candidate key; a relation without any is in BCNF. A UNIQUE column that may be NULL is not a candidate key. Dependencies that hold only when a nullable column is set, such as `permit_id` -> `vehicle_id` in sessions, are not part of this analysis; composite foreign keys keep those values consistent. Historical values fixed when a row is created (`expires_at` in `access_codes`, `notice_deadline_at` in `parking_registrations`, and `fee_vnd` in `parking_violations`) are not treated as functional dependencies on current policy rules.

| Relation | Candidate keys | Other dependencies | Normal form |
|--------|--------|------------|---|
| `person_types` | {person_type_id}, {name} | None | BCNF |
| `persons` | {person_id}, {email} | None | BCNF |
| `app_users` | {user_id}, {username}, {person_id, role} | None | BCNF |
| `vehicle_types` | {vehicle_type_id}, {name} | None | BCNF |
| `vehicles` | {vehicle_id} | `plate_hmac` -> `plate_enc`, `plate_masked`, `vehicle_type_id`; `plate_enc` -> `plate_hmac` | 2NF |
| `permits` | {permit_id} | None | BCNF |
| `cards` | {card_id}, {card_uid_hmac} | None | BCNF |
| `access_codes` | {code_id}, {code_hmac} | None | BCNF |
| `gates` | {gate_id}, {gate_name} | None | BCNF |
| `gate_lanes` | {lane_id}, {gate_id, lane_name} | None | BCNF |
| `access_policies` | {policy_id} | None | BCNF |
| `guest_passes` | {guest_pass_id} | None | BCNF |
| `blacklist` | {blacklist_id} | None | BCNF |
| `parking_sessions` | {session_id} | None | BCNF |
| `gate_events` | {event_id}, {request_id} | None | BCNF |
| `alerts` | {alert_id} | None | BCNF |
| `audit_logs` | {audit_id} | None | BCNF |
| `parking_areas` | {area_id}, {area_code}, {area_name} | None | BCNF |
| `parking_registrations` | {registration_id} | None | BCNF |
| `parking_area_assignments` | {assignment_id} | `session_id` -> `vehicle_id` | 2NF |
| `parking_violations` | {violation_id}, {session_id, violation_type, period_no} | `session_id` -> `vehicle_id`; `fee_fund` has one allowed value | 1NF |

## Appendix D. Benchmark at 10,000 Gate Events

| Query | Rows read before | Rows read after | ms before | ms after |
|---------|-----:|-----:|----:|----:|
| Q1 Daily traffic, one month | 12,921 | 4,796 | 7.6 | 6.6 |
| Q2 Monthly traffic, all data | 65,012 | 65,012 | 71.9 | 85.4 |
| Q3 Peak hours, one month | 6,078 | 2,026 | 2.8 | 2.1 |
| Q4 Dwell time, one month | 6,067 | 2,015 | 3.7 | 3.1 |
| Q5 Cross-gate exits, one month | 5,309 | 1,072 | 3.3 | 1.7 |
| Q6 Vehicles on campus now | 4,781 | 31 | 1.4 | 0.1 |
| Q7 Rejected scans, one month | 10,104 | 883 | 3.8 | 1.1 |
| Q8 Open alerts | 394 | 394 | 0.3 | 0.2 |

*Table D1. Before and after the first four indexes, measured in the same way as Table 2.*
