# CampusFlow — ERD v3.3 & relational schema (Dec 23)

Source of truth: `sql/schema.sql`. The "Schema" section below is generated from the live database by `schema_doc.py`, so it matches the SQL exactly; regenerate it after every schema change.
Tests on MySQL 8.4.2 and 8.0.46: `test_constraints.sql` (run with `sql/run_tests.py`) — all 37 expected rejections fire on the intended constraint or trigger (checked by error number and name); `test_concurrency_db.py` — two threads racing on the same vehicle's entry and on the same EXIT code, exactly one wins in 20/20 rounds each. Procedures: `sql/procedures.sql` (section "Procedures" below); `test_procedures.py` (61 checks) and `test_concurrency_procs.py` (20 race scenarios) pass, see `docs/test_plan.md`.
Diagrams: `docs/erd/campusflow_physical_erd.png` (physical ERD), `docs/erd/campusflow.dbml` (DBML source; the PNG is drawn from it by `docs/erd/figures/erd_physical.py`). 17 entities, 36 relationships. Policy choice: `policy_select.sql` (reference query, tested).

## Schema (generated; _pk_ = primary key, types without UNSIGNED, no NULL mark = NOT NULL)

- **person_types**(_person_type_id_ tinyint, name varchar(30))
  - UNIQUE: (name)
- **persons**(_person_id_ int, person_type_id tinyint, full_name varchar(100), email varchar(255), phone_enc varbinary(255) NULL, status enum('ACTIVE','INACTIVE'))
  - UNIQUE: (email)
  - FK: (person_type_id) → person_types(person_type_id)
- **app_users**(_user_id_ int, person_id int, username varchar(50), password_hash varchar(255), role enum('GUARD','OWNER','ADMIN','ANALYST'), is_active tinyint(1))
  - UNIQUE: (person_id,role); (username)
  - FK: (person_id) → persons(person_id)
- **vehicle_types**(_vehicle_type_id_ tinyint, name varchar(30))
  - UNIQUE: (name)
- **vehicles**(_vehicle_id_ int, vehicle_type_id tinyint, owner_person_id int NULL, plate_hmac binary(32), plate_enc varbinary(255), plate_masked varchar(20), status enum('ACTIVE','RETIRED'), active_plate binary(32) NULL GENERATED)
  - UNIQUE: (active_plate)
  - FK: (owner_person_id) → persons(person_id); (vehicle_type_id) → vehicle_types(vehicle_type_id)
- **permits**(_permit_id_ int, vehicle_id int, valid_from datetime, valid_until datetime NULL, status enum('ACTIVE','SUSPENDED','REVOKED'))
  - UNIQUE: (permit_id,vehicle_id)
  - FK: (vehicle_id) → vehicles(vehicle_id)
  - CHECK: ((valid_until is null) or (valid_until > valid_from))
- **cards**(_card_id_ int, person_id int, card_uid_hmac binary(32), status enum('ACTIVE','SUSPENDED','REVOKED'), issued_at datetime)
  - UNIQUE: (card_uid_hmac)
  - FK: (person_id) → persons(person_id)
- **access_codes**(_code_id_ int, vehicle_id int, code_type enum('ENTRY','EXIT'), code_hmac binary(32), created_at datetime(3), expires_at datetime(3), used_at datetime(3) NULL, revoked_at datetime(3) NULL, valid_flag tinyint NULL GENERATED)
  - UNIQUE: (code_hmac); (code_id,vehicle_id); (vehicle_id,valid_flag)
  - FK: (vehicle_id) → vehicles(vehicle_id)
  - CHECK: (expires_at > created_at); ((used_at is null) or (revoked_at is null))
- **gates**(_gate_id_ smallint, gate_name varchar(50), status enum('ACTIVE','INACTIVE'))
  - UNIQUE: (gate_name)
- **gate_lanes**(_lane_id_ smallint, gate_id smallint, lane_name varchar(50), direction enum('IN','OUT'), status enum('ACTIVE','INACTIVE')) — lane_id / gate_id are immutable; direction changes are audited
  - UNIQUE: (gate_id,lane_name)
  - FK: (gate_id) → gates(gate_id)
- **access_policies**(_policy_id_ smallint, person_type_id tinyint NULL, vehicle_type_id tinyint NULL, gate_id smallint NULL, time_from time NULL, time_to time NULL, action enum('ALLOW','DENY'), priority smallint, max_dwell_minutes int NULL, status enum('ACTIVE','INACTIVE'))
  - FK: (gate_id) → gates(gate_id); (person_type_id) → person_types(person_type_id); (vehicle_type_id) → vehicle_types(vehicle_type_id)
  - CHECK: ((time_from is null) = (time_to is null)); (time_from <> time_to); ((max_dwell_minutes is null) or ((action = 'ALLOW') and (max_dwell_minutes > 0)))
- **guest_passes**(_guest_pass_id_ int, vehicle_id int, person_type_id tinyint, issued_by int, visitor_name varchar(100), visitor_phone_enc varbinary(255) NULL, issued_at datetime(3), valid_until datetime(3), status enum('ACTIVE','REVOKED'))
  - UNIQUE: (guest_pass_id,vehicle_id)
  - FK: (issued_by) → app_users(user_id); (person_type_id) → person_types(person_type_id); (vehicle_id) → vehicles(vehicle_id)
  - CHECK: (valid_until > issued_at)
- **blacklist**(_blacklist_id_ int, vehicle_id int, reason varchar(255), valid_from datetime, valid_until datetime NULL)
  - FK: (vehicle_id) → vehicles(vehicle_id)
  - CHECK: ((valid_until is null) or (valid_until > valid_from))
- **parking_sessions**(_session_id_ bigint, vehicle_id int, permit_id int NULL, guest_pass_id int NULL, entry_card_id int NULL, entry_code_id int NULL, exit_code_id int NULL, entry_lane_id smallint, exit_lane_id smallint NULL, policy_id smallint NULL, applied_person_type_id tinyint, applied_max_dwell_minutes int NULL, entry_time datetime(3), exit_time datetime(3) NULL, open_flag tinyint NULL GENERATED)
  - UNIQUE: (entry_code_id); (exit_code_id); (guest_pass_id); (session_id,vehicle_id); (vehicle_id,open_flag)
  - FK: (entry_card_id) → cards(card_id); (entry_code_id,vehicle_id) → access_codes(code_id,vehicle_id); (entry_lane_id) → gate_lanes(lane_id); (exit_code_id,vehicle_id) → access_codes(code_id,vehicle_id); (exit_lane_id) → gate_lanes(lane_id); (guest_pass_id,vehicle_id) → guest_passes(guest_pass_id,vehicle_id); (permit_id,vehicle_id) → permits(permit_id,vehicle_id); (applied_person_type_id) → person_types(person_type_id); (policy_id) → access_policies(policy_id); (vehicle_id) → vehicles(vehicle_id)
  - CHECK: ((permit_id is null) <> (guest_pass_id is null)); ((exit_time is null) or (exit_time >= entry_time)); ((exit_lane_id is null) = (exit_time is null)); ((entry_card_id is null) or (entry_code_id is null)); ((exit_code_id is null) or (exit_time is not null)); ((entry_code_id is null) or (exit_code_id is null) or (entry_code_id <> exit_code_id)); ((applied_max_dwell_minutes is null) or ((policy_id is not null) and (applied_max_dwell_minutes > 0))); ((guest_pass_id is null) or ((entry_card_id is null) and (entry_code_id is null) and (exit_code_id is null)))
- **gate_events**(_event_id_ bigint, request_id varchar(64), request_fingerprint binary(32) NULL, lane_id smallint, vehicle_id int NULL, session_id bigint NULL, card_id int NULL, code_id int NULL, guest_pass_id int NULL, guard_user_id int NULL, direction enum('IN','OUT'), result enum('ACCEPTED','REJECTED'), reject_reason varchar(40) NULL, override_reason varchar(255) NULL, event_time datetime(3), accepted_session_id bigint NULL GENERATED)
  - UNIQUE: (accepted_session_id,direction); (event_id,session_id); (request_id)
  - FK: (card_id) → cards(card_id); (code_id,vehicle_id) → access_codes(code_id,vehicle_id); (guard_user_id) → app_users(user_id); (guest_pass_id,vehicle_id) → guest_passes(guest_pass_id,vehicle_id); (lane_id) → gate_lanes(lane_id); (session_id,vehicle_id) → parking_sessions(session_id,vehicle_id); (vehicle_id) → vehicles(vehicle_id)
  - CHECK: ((vehicle_id is not null) or ((session_id is null) and (code_id is null) and (guest_pass_id is null))); ((guard_user_id is null) = (override_reason is null)); ((result = 'REJECTED') = (reject_reason is not null))
- **alerts**(_alert_id_ bigint, session_id bigint NULL, event_id bigint NULL, alert_type enum('DUPLICATE_ENTRY','EXIT_WITHOUT_SESSION','OVERSTAY','EXPIRED_PASS','BLACKLIST_HIT','MANUAL_OVERRIDE'), created_at datetime(3), resolved_at datetime(3) NULL, resolved_by int NULL, dedupe_session_id bigint NULL GENERATED)
  - UNIQUE: (dedupe_session_id,alert_type)
  - FK: (event_id) → gate_events(event_id); (event_id,session_id) → gate_events(event_id,session_id); (resolved_by) → app_users(user_id); (session_id) → parking_sessions(session_id)
  - CHECK: ((session_id is not null) or (event_id is not null)); ((resolved_at is null) = (resolved_by is null)); ((resolved_at is null) or (resolved_at >= created_at))
- **audit_logs**(_audit_id_ bigint, changed_by int, table_name varchar(64), record_id bigint, action enum('INSERT','UPDATE','DELETE'), old_value json NULL, new_value json NULL, changed_at datetime(3))
  - FK: (changed_by) → app_users(user_id)
  - CHECK: ((old_value is not null) or (new_value is not null))

## Column semantics worth knowing
- `vehicles`: a row never changes owner (trigger `trg_vehicles_owner_fixed`; only NULL → a person is allowed). Sale = retire the old row (status RETIRED) + new row for the new owner. `active_plate` = plate_hmac while ACTIVE, NULL when RETIRED → at most one ACTIVE row per plate. Gate procedures look vehicles up by `active_plate`.
- `permits` validity is the half-open interval [valid_from, valid_until) (NULL valid_until = open-ended). Non-revoked permits (ACTIVE or SUSPENDED) of one vehicle never overlap (triggers `trg_permits_no_overlap_ins/_upd`), so at any moment at most one permit can match an entry. Renewal = a new permit starting at the old valid_until; a SUSPENDED permit cannot be bypassed by issuing an overlapping one; after REVOKED a new permit may be issued.
- `permits` and `access_codes` have no person column: the permit holder and the code issuer are `vehicles.owner_person_id`, which never changes for a row. Triggers `trg_permits_owned` / `trg_access_codes_owned` refuse them for a vehicle without an owner.
- `access_codes.valid_flag` = 1 while unused and unrevoked, NULL otherwise. Expiry (`expires_at`) is checked in procedures; a scheduled event revokes expired codes.
- `parking_sessions.applied_person_type_id` = person type at entry (owner's type for a permit session, the pass's type for a guest session). Statistics by person type group by it.
- `parking_sessions.open_flag` = 1 while open. `applied_max_dwell_minutes` = the policy's limit copied at entry; OVERSTAY uses it, so later policy edits do not change old sessions. NULL = no limit.
- `gate_events.direction` = the operation requested (entry or exit procedure), not the lane's direction (needed for WRONG_DIRECTION).
- `gate_events.code_id` = the code scanned, only when it belongs to the event's vehicle. Plate/code mismatch → vehicle_id from the plate, code_id NULL, reject_reason CODE_MISMATCH.
- `gate_events.accepted_session_id` = session_id of ACCEPTED events only; UNIQUE(accepted_session_id, direction) → a session has at most one accepted IN and one accepted OUT event; rejected events for a session repeat freely.
- Timestamps compared with each other (sessions, events, access codes, guest passes, alerts) are DATETIME(3) and written with NOW(3); a DATETIME(0) column would round the milliseconds and make created_at >= entry_time wrong either way.
- `gate_events.reject_reason` uses a fixed list of codes, so a credential the system did not recognise is still visible in the log (its id column stays NULL):

  | Code | Meaning |
  |---|---|
  | UNKNOWN_VEHICLE | plate not read or no ACTIVE vehicle row (and no guest pass possible) |
  | NO_CREDENTIAL | registered vehicle, nothing presented |
  | UNKNOWN_CARD / UNKNOWN_CODE | card UID / QR token matches no card / code |
  | CARD_INVALID | card SUSPENDED/REVOKED, holder INACTIVE, or not the vehicle owner's |
  | OWNER_INACTIVE | the vehicle's owner is an INACTIVE person (entry by code or guard override; a card gives CARD_INVALID) |
  | PERMIT_INVALID | no permit valid now (expired, SUSPENDED, REVOKED) |
  | CODE_EXPIRED / CODE_REVOKED / CODE_USED / CODE_WRONG_TYPE | code exists but cannot be used for this operation |
  | CODE_MISMATCH | code belongs to another vehicle |
  | PASS_INVALID | guest pass expired (entry), REVOKED, already used, or vehicle now has an owner |
  | BLACKLISTED | plate banned (entry) |
  | POLICY_DENY | an access policy denies this entry |
  | DUPLICATE_ENTRY | vehicle already has an open session |
  | NO_OPEN_SESSION | exit without an open session |
  | CREDENTIAL_MISMATCH | exit credential does not match the session (e.g. another vehicle's pass) |
  | REQUEST_CONFLICT | returned only, never stored: the request_id was already used for a different request (other lane, plate, credential, direction or guard); nothing is written and the gate must send a new id |
  | WRONG_DIRECTION | entry at an OUT lane or exit at an IN lane |
  | GATE_INACTIVE / LANE_INACTIVE | gate or lane switched off |

- `gate_events.guard_user_id` = the guard who made a manual OVERRIDE (then override_reason is required). It is not the lane operator; normal events have NULL.
- `alerts`: when both session_id and event_id are set the event must belong to that session (composite FK). A DUPLICATE_ENTRY event therefore records the already-open session.
- `alerts.dedupe_session_id` = IF(alert_type = 'MANUAL_OVERRIDE', NULL, session_id), with UNIQUE(dedupe_session_id, alert_type). Effect: every other type has at most one alert per session (2nd OVERSTAY for a session is rejected); MANUAL_OVERRIDE may repeat for the same session (entry and exit override); alerts with no session (e.g. EXIT_WITHOUT_SESSION, BLACKLIST_HIT on a rejected entry) are not limited by this key, because UNIQUE allows many NULLs (BLACKLIST_HIT is limited by the procedure, rule 7). Verified by test_constraints.sql.
- Composite FKs are skipped by MySQL when any column is NULL. That is why `ck_events_vehicle_known` requires vehicle_id whenever session/code/guest pass is set, and why single-column FKs on alerts.session_id / alerts.event_id are kept.
- CHECK treats UNKNOWN (a comparison with NULL) as passing: write `x IS NOT NULL AND x = y`, not just `x = y`.

## Normalization and justified redundancy

Analysis details (candidate keys, FDs and normal form of all 21 relations): final report, Section 2.2 and Appendix C. The report replaces the design document's count (15 of 17 in BCNF): it adds the four parking-policy relations and treats `access_codes.expires_at` as a historical value.

- Generated columns (`open_flag`, `valid_flag`, `active_plate`, `accepted_session_id`, `dedupe_session_id`) are excluded: the DBMS computes them from the same tuple. Nullable UNIQUE columns are not candidate keys.
- **Unconditional FDs** (determinant never NULL): 18 of the 21 relations are in BCNF. Three are below 3NF:
  - `vehicles`, 2NF: plate_hmac → plate_enc, plate_masked, vehicle_type_id (a sale copies them to the new row).
  - `parking_area_assignments`, 2NF: session_id → vehicle_id.
  - `parking_violations`, 1NF: session_id → vehicle_id, and session_id is part of the candidate key {session_id, violation_type, period_no}; `fee_fund` has one allowed value.
  - In both parking tables a composite FK to `parking_sessions` rejects a wrong vehicle_id.
- **Values fixed when a row is created** are historical facts, not FDs on current rules: `access_codes.expires_at`, `parking_registrations.notice_deadline_at`, `parking_violations.fee_vnd`. A later change of the code lifetime, the working-day rule or the fees must not alter existing rows.
- **Conditional dependencies on nullable references** are reported separately: for each non-null subset we check whether the determinant is unique there. `guest_pass_id`, `entry_code_id`, `exit_code_id` are UNIQUE in `parking_sessions`, so they cause no repetition; `permit_id → vehicle_id` does repeat (many sessions per permit), as do `session_id / code_id / guest_pass_id → vehicle_id` in `gate_events`.
- The table below separates **redundant values** from **historical facts** (`applied_person_type_id` of a permit session) and **independent references** (`alerts.session_id` of an alert with no event). Assurance differs: composite FKs and CHECKs are enforced by the DBMS; snapshots are written by procedures; `plate_masked` is written by the application and not checked by the database.

| Attribute | Determined by / records | Why it is kept | Kept consistent by |
|---|---|---|---|
| `parking_sessions.vehicle_id` | permit / guest pass | UNIQUE(vehicle_id, open_flag) for one open session; lock the vehicle row first; target of composite FKs | composite FKs (permit, pass, codes, vehicle) |
| `parking_sessions.applied_max_dwell_minutes` | policy at entry | historical snapshot: later policy edits must not change OVERSTAY for old sessions | CHECK (needs policy_id, > 0) |
| `parking_sessions.applied_person_type_id` | owner's type / pass's type | historical snapshot: a person's type can change (student → staff); past statistics must not change; also the type the entry policy was evaluated with | procedure sets it at entry (pass type for guest sessions) |
| `access_codes.used_at` | session that used it | records when the code was consumed and lets its availability (`valid_flag`) be decided locally, without querying parking_sessions (generated columns cannot read other tables) | procedure sets it in the same transaction as the session's code id; UNIQUE(entry/exit_code_id) |
| `gate_events.vehicle_id` | session, code, pass | rejected events have no session; the plate is still logged | composite FKs + `ck_events_vehicle_known` |
| `alerts.session_id` with `event_id` | event's session | OVERSTAY / EXPIRED_PASS have a session but no event; DUPLICATE_ENTRY etc. have both; dedupe needs session_id | composite FK (event_id, session_id) |
| `vehicles.plate_enc`, `plate_masked`, `vehicle_type_id` | plate_hmac (same plate on RETIRED rows) | the decryption key is outside the DB, so the DB cannot build the masked plate; guards need it without the key | written once by the app; `sp_transfer_vehicle` copies them unchanged |

Removed because they were transitive dependencies with no such reason:
- `parking_sessions.person_id` (card holder = entry_card_id → cards.person_id).
- `permits.person_id` and `access_codes.issued_by_person_id` (v3.1): since a vehicle row never changes owner, `vehicle_id → owner_person_id` holds, so holder / issuer = `vehicles.owner_person_id`. Nothing is lost, history included.

## Procedures (`sql/procedures.sql`)

Every gate operation and every write with a business rule goes through one of these. Gate procedures never SIGNAL for a refused scan: they log `gate_events` (REJECTED + `reject_reason`) and return. The others SIGNAL `45000` with a message and change nothing.

| Procedure | Caller | Parameters (IN → OUT) | Does |
|---|---|---|---|
| `sp_entry` | gate | request_id, lane_id, plate_hmac, card_uid_hmac, code_hmac → result, reject_reason, session_id | Entry by owner card, ENTRY code, or (nothing presented, ownerless vehicle) guest pass by plate |
| `sp_exit` | gate | same as sp_entry | Exit by owner card, EXIT code, or the session's guest pass |
| `sp_guard_override_entry` | GUARD | request_id, lane_id, plate_hmac, guard_user_id, override_reason → same | Entry without a credential; owner status, permit, blacklist, open session and policy still checked; MANUAL_OVERRIDE |
| `sp_guard_override_exit` | GUARD | same | Exit whatever the credentials; no open session → only logged; MANUAL_OVERRIDE |
| `sp_create_access_code` | OWNER | user_id, vehicle_id, code_type, code_hmac → code_id, expires_at | ENTRY (off campus) or EXIT (on campus) code, 1 hour, needs a valid permit, and for EXIT the permit used at entry still ACTIVE; revokes the previous valid code |
| `sp_revoke_access_code` | OWNER | user_id, code_id → revoked | Owner cancels a code; FALSE if it was no longer valid |
| `sp_issue_guest_pass` | GUARD | guard_user_id, plate_hmac, plate_enc, plate_masked, vehicle_type_id, person_type_id, visitor_name, visitor_phone_enc, valid_until → guest_pass_id, vehicle_id | Creates the ownerless vehicle row for a new plate; refused for owned / banned / on-campus vehicles; valid for 7 days at most; revokes unused older passes; two guards with the same new plate → the loser retries on the winner's row |
| `sp_cancel_guest_pass` | GUARD | guard_user_id, guest_pass_id | Cancels a pass no visit has used (e.g. mistyped plate); refused once used; written to `audit_logs` |
| `sp_issue_permit` | ADMIN | user_id, vehicle_id, valid_from, valid_until → permit_id | Issue / renew (vehicle row locked; overlap trigger as backstop); audited |
| `sp_assign_owner` | ADMIN | user_id, vehicle_id, person_id | Ownerless vehicle → owner; revokes its ACTIVE guest passes; refused on campus or for a banned plate; audited |
| `sp_transfer_vehicle` | ADMIN | user_id, vehicle_id, new_owner_person_id → new_vehicle_id | Sale in one transaction (see rules); audited |

Internal, not granted to any role: `sp_gate_entry_core`, `sp_gate_exit_core`, `sp_lock_vehicle_by_plate`, `fn_user_has_role`.

Implementation rules:
- Each call: COMMIT any caller transaction, READ COMMITTED, one transaction. The procedure owns the transaction: the app must not call it with pending writes on the connection, and work that must be atomic goes in one procedure.
- Time = NOW(3) read once, before waiting for the vehicle lock (tests move it with SET TIMESTAMP), so validity is judged when the request arrived, not when the lock was obtained. Never call NOW() again later in a procedure: its value moves with every statement there (it is fixed only inside a function or trigger). For an exit that arrived before its entry committed, exit_time / used_at / revoked_at are raised to entry_time; gate_events.event_time keeps the request time. An EXIT code's created_at is raised the same way.
- The access policy is read FOR SHARE: an uncommitted edit is waited for, and the chosen policy cannot be edited until the session is committed and the freeze trigger protects it (test C15).
- Guard override: the caller (role, @app_user_id, reason) is checked before the request_id lookup, so a replay also needs the right guard.
- The vehicle row is always locked by PRIMARY KEY (`sp_lock_vehicle_by_plate` looks the plate up without a lock, locks the row, re-checks it is still ACTIVE). Locking through the `active_plate` index deadlocked with `sp_transfer_vehicle` (found by test C11).
- Idempotency: a known request_id returns the stored result; two identical request_ids at the same instant → the loser catches the duplicate key on `gate_events.request_id` and returns the winner's result.
- Entry check order: lane direction → gate / lane ACTIVE → blacklist → vehicle known → no open session → credential → owner ACTIVE → permit (or guest pass) → policy. Exit: lane direction → gate / lane ACTIVE → vehicle known → open session → credential (REVOKED / SUSPENDED rejected, validity windows not checked).
- Card and code both presented (entry and exit) → the card alone decides and the code is ignored, by design: a refused card is not rescued by a valid code, and the event is logged with the card's result and no code_id. The ignored code is not marked used; if the request is accepted, the vehicle's valid code of that type is revoked as in any session change (see below).
- An unusable code (UNKNOWN_CODE, CODE_MISMATCH, CODE_WRONG_TYPE, CODE_USED, CODE_REVOKED, CODE_EXPIRED) is rejected and logged. There is no lock-out: the token has 128 random bits, and a lock-out would let anyone at the gate disable another driver's valid code (test R9).
- Alerts: DUPLICATE_ENTRY and EXPIRED_PASS once per session; BLACKLIST_HIT once per plate while unresolved; EXIT_WITHOUT_SESSION on every exit scan with no open session; MANUAL_OVERRIDE for each accepted override (a refused override is only logged).

## Rules enforced in procedures / triggers (not by DDL)
- Entry card belongs to the vehicle's owner (cards belong to people, not vehicles), and the card holder must be an ACTIVE person (restricting an individual = person INACTIVE: their vehicles cannot enter by card, code or override. Disabling only the web account does not affect issued permits or codes).
- entry_code_id has code_type ENTRY; exit_code_id has code_type EXIT; an EXIT code can be created only while the vehicle has an open session.
- Automatic code revocation, in the same transaction as the session change:

  | Event | Code revoked automatically |
  |---|---|
  | A session OPENS successfully (by any means: card, code, override) | the vehicle's valid ENTRY code |
  | A session CLOSES successfully (by any means) | the vehicle's valid EXIT code |

  Exit also checks code.created_at >= session.entry_time. Revoking a code never closes a session: the vehicle stays on campus until it actually passes an OUT lane.
- Lock order for every writer (procedures AND scheduled events): vehicle row → session → code / permit / pass. Scheduled events re-check the session is still open after locking, so no OVERSTAY / EXPIRED_PASS for a session just closed.
- Code use: lock vehicle row (FOR UPDATE) → check code → set used_at and the session's code id in one transaction. UNIQUE(entry_code_id / exit_code_id) is the last line of defence.
- Codes are revoked only while valid_flag = 1 (keeps used_at / revoked_at exclusive).
- `sp_revoke_access_code`: the vehicle's owner may cancel its valid code at any time (sets revoked_at). This is in addition to the automatic revoke on session close, not a replacement: security must hold even if the owner forgets.
- `sp_revoke_access_code` and code creation: the caller must be the vehicle's owner.
- persons.person_type_id is not VISITOR/DELIVERY; guest_passes.person_type_id is VISITOR or DELIVERY.
- Guest passes only for vehicles with no owner (checked at issue time; a guest vehicle that later gets an owner keeps its old passes as history).
- One usable guest pass per vehicle, and the latest issue wins: a new pass revokes any unused ACTIVE pass of the vehicle, even one another guard has just issued, and its visitor type and valid_until apply (tests R6c, C16). Both calls succeed and the first guard is not notified; the replaced pass stays as a REVOKED row with its `issued_by`. The rule lets a guard correct a pass by issuing it again. A vehicle on campus cannot get a new pass, so a pass in use is never replaced.
- Giving an owner to an ownerless vehicle revokes all its ACTIVE guest passes in the same transaction. Entry with a guest pass also checks vehicles.owner_person_id IS NULL (defence in depth), so an old pass can never bypass the registered-vehicle rules.
- What is checked on entry and on exit (decision §9.10). Times are compared with NOW(3) on every scan; the scheduled revoke-expired-codes event is cleanup only: an expired code is rejected with CODE_EXPIRED whether or not the event has revoked it.

  | Check | Entry | Exit |
  |---|---|---|
  | Permit validity window | checked | not checked |
  | Guest pass validity window | checked | not checked (EXPIRED_PASS alert while on campus, exit allowed) |
  | Access code expires_at > NOW(3) | checked | checked (expired EXIT code → owner uses the card or a new code) |
  | Credential REVOKED / SUSPENDED (card, permit, pass, code) | rejected | rejected (guard override can let the vehicle out) |
  | Owner is an ACTIVE person | checked (card, code, override) | card only (CARD_INVALID); a code issued earlier or an override still works (an inactive owner cannot create a new code) |
  | Access policy | checked | not checked |
  | Gate and lane ACTIVE | checked | checked |
  | Blacklist | checked, by plate across all vehicle rows (see below) | not checked |

- guest_passes.issued_by and gate_events.guard_user_id are GUARD accounts.
- entry_lane direction = IN, exit_lane direction = OUT; gate and lane must be ACTIVE. Historical event reports resolve configured lane direction from append-only lane audit history; sessions keep their original lane references.
- Blacklist scope: it bans VEHICLES, identified by plate, for a period (valid_until NULL = permanent). Only ADMIN adds or lifts a ban (audited). Applies to every vehicle, unregistered ones included. Blocks ENTRY only: a vehicle already on campus may leave. A banned vehicle cannot get a guard override, a guest pass (issue procedure refuses) or an ownership transfer. Banning individual drivers is out of scope: drivers using an access code or a guest pass are not identified; registered people are restricted through person status, cards and permits.
- Blacklist check on entry looks at every vehicle row with the same `plate_hmac`, RETIRED rows included, so a ban follows the plate even if a sale bypassed `sp_transfer_vehicle`.
- An accepted event must match its session: the entry event's lane and credential equal the session's entry lane and entry card / code; the exit event's lane equals exit_lane_id. Both written in the same transaction (DB guarantees at most one accepted IN / OUT per session).
- BLACKLIST_HIT: create a new alert only if the vehicle has no unresolved one (alerts.event_id → gate_events.vehicle_id), checked after locking the vehicle row.
- `sp_transfer_vehicle`, in ONE transaction, vehicle row locked: refuse if the vehicle has an open session or an active blacklist entry; revoke its non-revoked permits (one audit row each, with the old status) and its valid code; retire the row; insert the new row for the new owner. An ownerless (guest) row may simply be given an owner (and its ACTIVE guest passes revoked).
- Permit issue / renewal: lock the vehicle row (FOR UPDATE) before inserting, so two concurrent issues are serialized; the overlap trigger is the backstop. Entry uses the single permit with valid_from <= NOW(3) < valid_until (or open-ended).
- Permits and codes are created only for vehicles with an owner (also enforced by triggers); the code-creating procedure checks the logged-in OWNER account's person is that owner.
- Access policy choice (`policy_select.sql`): only ACTIVE policies; matching person type / vehicle type / gate (NULL = any) and time window (both NULL = all day; time_from > time_to crosses midnight; end exclusive). Winner: highest priority → DENY over ALLOW → most specific (count of non-NULL person type, vehicle type, gate) → lowest policy_id. No match → ALLOW, no dwell limit. The winning ALLOW policy's id and max_dwell_minutes are stored on the session.
- Overstay: `NOW(3)` (or exit_time) > entry_time + applied_max_dwell_minutes, compared as timestamps, no rounding. Same rule in both views and in the scheduled event.
- Policies with history are never edited (trigger `trg_policies_frozen`): set status INACTIVE and create a new policy. Unused policies may be edited or deleted.
- A gate has ≥ 1 lane.
- gate_events / audit_logs append-only (triggers).
- Security triggers (triggers.sql), added Dec 22:
  - persons are never VISITOR / DELIVERY (those are guest-pass types only);
  - a card keeps its holder, UID and issue time; a lane keeps its gate while its direction may change; an account keeps its person, role and username; person type names never change (procedures compare them with 'VISITOR' / 'DELIVERY');
  - a ban can only be shortened, never to a time already past, and deleted only before it starts; admins lift bans only through `sp_lift_blacklist`, which deletes a ban that has not started (including one created in the same second) and ends one in force at now;
  - system actor: `persons.person_id = 0` / `app_users.user_id = 0` (INACTIVE, cannot log in, locked) is `audit_logs.changed_by` for changes made outside the app (root maintenance, scheduled events);
  - every change to persons, app_users, cards, gates, gate_lanes, access_policies, blacklist, vehicle_types and person_types writes one `audit_logs` row; the actor is `@app_user_id`, which must be an active ADMIN; application accounts that do not set it are refused. `permits` and `vehicles` change only through procedures, which write their own audit rows.
- Every procedure with a user parameter requires it to equal `@app_user_id` (set by the backend for the logged-in user).
- Gate idempotency (FR6): `gate_events.request_fingerprint` = SHA-256 of the whole request (entry / exit, lane, plate / card / code HMACs, guard, override reason). A retry with the same request_id and the same fingerprint replays the first answer; the same request_id with another fingerprint returns REJECTED / REQUEST_CONFLICT and writes nothing (also when the two arrive at the same instant).
- Permit status (`sp_set_permit_status`): ACTIVE <-> SUSPENDED, ACTIVE / SUSPENDED -> REVOKED; REVOKED is final.
- Vehicle registration (`sp_register_vehicle`): refused for a plate that is already ACTIVE (use assign owner / transfer) or banned. `sp_assign_owner` also refuses a banned plate (Dec 24).

## Query rules for the app and reports
- Owner history (FR11, web): show only sessions that have a permit (`permit_id IS NOT NULL`) of a vehicle the owner owns — sessions opened by the owner's card or by the owner's access code. Guest-pass sessions from before the vehicle was registered have no permit, so they never appear: the owner sees only data tied to themselves.
- Statistics by person type (FR12, FR14): group by `parking_sessions.applied_person_type_id` (the type at entry). Never join to the person's or the vehicle owner's current type.

## Assumptions (confirmed by Quyen)
1. Every app user (guard, admin, analyst, owner) is a row in `persons`. A person may hold several accounts, at most one per role (a guard with a car has a GUARD and an OWNER account).
2. Exit by card is recorded only in `gate_events.card_id` (no `exit_card_id` on sessions).
3. Alerts record who resolved them (`resolved_by`).
4. Blacklist `valid_until` NULL = permanent.
5. Guest passes are issued only to vehicles without an owner. Registered vehicles enter with the owner's card, an access code, or a guard override.
6. A registered vehicle whose permit has expired cannot enter by any route until the permit is renewed.
7. BLACKLIST_HIT: at most one unresolved alert per vehicle; every attempt is still logged in `gate_events`.
8. Vehicle sale = retire old row + new row (see vehicles above).
9. Assigning an owner to a guest vehicle revokes its ACTIVE guest passes.
10. The owner can cancel a valid access code at any time (web button + `sp_revoke_access_code`). No schema change: `revoked_at` already exists. Who revoked it (owner vs system) is not stored.
11. Blacklist targets vehicles (by plate), entry only; banning individual drivers is out of scope (see rules).
12. A guest vehicle that gets registered keeps its row (owner NULL → person); privacy of earlier guest sessions comes from the owner-history query rule (permit sessions only).
13. Two matching policies with the same priority and action: the more specific one wins, then the lower policy_id (deterministic).
14. A person's type at entry is stored on the session (`applied_person_type_id`, named like `applied_max_dwell_minutes`: both are values captured at entry); reports use it.
15. A vehicle has at most one non-revoked permit at any moment (no overlapping ACTIVE/SUSPENDED permits); renewal starts where the old permit ends.
16. Guest passes are recognised by plate: the gate reads the plate and finds the vehicle's valid pass. No pass token / QR is stored.
17. An unrecognised credential is recorded through `reject_reason` codes (UNKNOWN_CARD, UNKNOWN_CODE, NO_CREDENTIAL…), not a credential_type column.

## History
- v3.3 (Dec 23, simplification): removed the 5-failure lock-out (access_codes.failed_attempts, sp_code_failed_scan, CODE_LOCKED) and gate_events.presented_code_id; 36 relationships.
- Design-review fixes (Dec 23, no table change): OWNER_INACTIVE, policy read FOR SHARE, actor check before replay, permit audit on sale, exact overstay rule, exit time never before entry time.
- Procedures (Dec 20, no schema change): `sql/procedures.sql` with the 10 public procedures above; procedure and race tests; vehicle row locked by primary key (deadlock found by C11 fixed).
- v1 (Dec 18): preliminary schema in CONTEXT.md §5.
- v2 (Dec 18): §9 decisions — gate_lanes, ENTRY/EXIT codes, policy_id on sessions, override columns, alert dedupe; removed sessions.person_id and access_codes.session_id.
- v3.2 final touches (Dec 20): person_type_id renamed applied_person_type_id; reject_reason code list; guest passes by plate (no token).
- v3.2 + permit overlap (Dec 20): triggers forbid overlapping non-revoked permits of one vehicle; half-open validity.
- v3.2 (Dec 20, review 5): parking_sessions.applied_person_type_id snapshot; access_policies.status + trigger freezing used policies; deterministic policy choice (specificity, then id) with tested reference query.
- v3.1 doc update (Dec 20, review 4, no schema change): automatic ENTRY-code revocation on session open; card holder must be ACTIVE; blacklist scope; no guest pass for banned vehicles; owner-history and per-type statistics query rules.
- v3.1 (Dec 20, review 3): removed permits.person_id and access_codes.issued_by_person_id (3NF; triggers keep owner fixed and require an owner); DATETIME(3) for access codes and guest passes; CHECKs exit code ⇒ session closed, entry code ≠ exit code; gate_events.accepted_session_id (one accepted IN/OUT per session); entry/exit check table; blacklist by plate; transfer in one transaction; justified-redundancy table.
- v3 (Dec 19): multi-account per person; gate_events.guest_pass_id; composite FKs on sessions and events; vehicles status/active_plate (sale rule); applied_max_dwell_minutes; presented_code_id; alert event/session consistency; extra CHECKs; STAFF → FACULTY_STAFF.
