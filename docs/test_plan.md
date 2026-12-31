# CampusFlow — procedure test plan (Dec 20)

Owner: Security & Testing (Hoang Ngoc), with Database (Quyen) writing each procedure.
Rule from CONTEXT.md §10: write these tests together with each procedure, not after.
Schema-level tests already pass: `test_constraints.sql` (37 rejections, each checked by error number and constraint / message) and `test_concurrency_db.py` (DB backstop for the two race cases). The tests below go through the procedures, the same way the gate simulator will.

**Status (Dec 20):** implemented in `sql/test_procedures.py` (P1–P8, R1–R26, Q1–Q2, T1–T6, plus extra checks R28–R30, X1; 61 checks as of Dec 23) and `sql/test_concurrency_procs.py` (C1–C9, C11–C17, C3b, C6b, C12b, R27; 50 rounds each, C1 / C6 / C8 / C11 also passed at 300 rounds). All pass on MySQL 8.0.46. The scheduled jobs (`sql/jobs.sql`) are called directly by C12, C12b, T1–T3 and R32. T7 is covered by `test_constraints.sql`. Run everything with `bash sql/run_all_tests.sh`.

Every test also checks the log: exactly one `gate_events` row per request_id, with the expected `result` and `reject_reason`; for accepted events, lane and credential equal the session's.

## Positive flows

| # | Scenario | Expected |
|---|---|---|
| P1 | Owner card + valid permit, IN lane | Entry accepted; session opened with permit_id, entry_card_id, applied_max_dwell_minutes from the winning ALLOW policy (NULL if none) |
| P2 | ENTRY code of the same vehicle, not expired | Entry accepted; code used_at set; session.entry_code_id = code |
| P3 | EXIT code created during the open session, at another gate's OUT lane | Exit accepted; session closed with exit_code_id; cross-gate exit visible via lanes |
| P4 | Owner card exit at any gate | Exit accepted; vehicle's valid EXIT code (if any) revoked |
| P5 | Guest pass, ownerless vehicle, VISITOR, daytime | Entry accepted; exit with the same pass accepted |
| P6 | Same request_id sent twice | Second call returns the first result; still one gate_events row, one session |
| P6b | Same request_id, different request (other vehicle, lane, credential, direction, an override) | REJECTED / REQUEST_CONFLICT, nothing written, the other vehicle does not get in; the identical retry still replays (Dec 22) |
| P8 | sp_transfer_vehicle on a clean vehicle | Old row RETIRED, permits REVOKED, valid code revoked, new row for new owner, all or nothing |
| P7 | Guard override entry for registered vehicle with valid permit | Accepted; gate_events.guard_user_id + override_reason set; MANUAL_OVERRIDE alert |

## Rejections

| # | Scenario | Expected |
|---|---|---|
| R1 | Expired permit + owner card | Rejected (PERMIT_INVALID) |
| R2 | Expired permit + guard override | Rejected; no session |
| R3 | Expired permit + owner tries to create EXIT code | Refused |
| R4 | Blacklisted vehicle, 3 attempts | 3 rejected events (BLACKLISTED); exactly 1 unresolved BLACKLIST_HIT alert |
| R5 | Guest pass after the vehicle was given an owner | Rejected; pass already REVOKED by the assign-owner procedure |
| R6 | Guest pass of an owned vehicle (issue attempt) | Issue procedure refuses |
| R7 | Expired ENTRY code (expires_at in the past, scheduled event not yet run) | Rejected (CODE_EXPIRED) |
| R8 | Code of vehicle B shown with plate of vehicle A | Rejected CODE_MISMATCH; logged with A's vehicle, code_id NULL; both codes stay valid |
| R9 | Unusable codes (unknown, another vehicle's, wrong type, used, revoked), some scanned 6 times | Each rejected with its own reason; the vehicle's valid code is not affected (no lock-out, Dec 23) |
| R10 | EXIT code made in session S1, vehicle exits by card, re-enters (S2), uses the code | Rejected (code revoked at S1 close) |
| R11 | Entry at an OUT lane | Rejected WRONG_DIRECTION |
| R12 | Entry while the vehicle already has an open session | Rejected; DUPLICATE_ENTRY alert linked to the open session |
| R13 | Exit with no open session | Rejected; EXIT_WITHOUT_SESSION alert |
| R14 | Side gate 23:00 (P1 policy) / visitor 23:00 (P2) | Rejected (POLICY_DENY) |
| R15 | Inactive gate or lane | Rejected |
| R16 | Owner cancels a valid code, then it is scanned | Cancel sets revoked_at; scan rejected (CODE_REVOKED); owner can create a new code right after |
| R17 | Someone other than the owner tries to cancel the code | Refused; code still valid |
| R18 | Vehicle sold by hand, bypassing sp_transfer_vehicle (old row RETIRED + banned, new ACTIVE row), arrives at the gate | Rejected BLACKLISTED: blacklist is checked by plate across all rows |
| R19 | sp_transfer_vehicle on a banned vehicle, or one on campus | Refused; nothing changed (one transaction) |
| R20 | Guest pass expired while on campus; exit with the pass | Exit accepted; EXPIRED_PASS alert (exit does not check validity windows) |
| R21 | Expired EXIT code at exit | Rejected CODE_EXPIRED; owner's card still works |
| R22 | Owner makes an ENTRY code, then enters by card; later (after exit) the ENTRY code is scanned | Code revoked when the session opened; scan rejected |
| R23 | Card of an INACTIVE person | Entry rejected |
| R23b | Owner INACTIVE: ENTRY code, guard override; then EXIT code while on campus | Entry rejected OWNER_INACTIVE (code not used up); exit accepted |
| R24 | Guard tries to issue a guest pass for a banned plate | Issue procedure refuses |
| R25 | Banned vehicle already on campus goes to an OUT lane | Exit accepted (blacklist blocks entry only) |
| R26 | Owner revokes a code while the vehicle is on campus | Code revoked; session stays open until a real exit |
| R27 | Two admins issue overlapping permits for one vehicle at the same instant | Exactly one succeeds (vehicle row lock; trigger as backstop) |
| R31 | Permit used at entry revoked while on campus, replacement permit issued, owner creates an EXIT code | Refused, no code issued; card exit rejected PERMIT_INVALID; guard override lets the vehicle out (Dec 23) |
| R32 | Expired code revoked later, by the cleanup event or by a new code; and a code cancelled while still valid | Gate CODE_EXPIRED and `sp_owner_codes` EXPIRED; the cancelled code stays CODE_REVOKED / REVOKED (Dec 23) |
| X4 | EXIT code requested before the entry committed | created_at = entry_time; the code works (Dec 23) |
| Q1 | Guest vehicle with 2 old guest-pass sessions is registered to B; B opens owner history | B sees only sessions with B's vehicle permit (none of the guest sessions) |
| Q2 | Per-type statistics after Q1 | The 2 old sessions still count as VISITOR/DELIVERY, not as B's type |

## Concurrency (procedure level)

| # | Scenario | Expected |
|---|---|---|
| C1 | Two gates call sp_entry for the same vehicle at the same instant (50 rounds) | Exactly one session opened, other rejected DUPLICATE_ENTRY; no deadlock |
| C2 | Two gates scan the same EXIT code at the same instant (50 rounds) | Exactly one exit accepted |
| C3 | Different vehicles at different gates in parallel | All accepted; run time close to the serial time of one request (no global lock) |
| C4 | Mixed entry/exit load from the simulator, many threads | No deadlock errors; invariants hold afterwards (≤ 1 open session per vehicle, ≤ 1 valid code per vehicle) |
| C5 | Two gates call sp_exit for the same vehicle with the owner's card at the same instant | Exactly one closes the session; the other is rejected (EXIT_WITHOUT_SESSION); both logged |
| C6 | The same request_id sent twice at the same instant (gate retry) | One gate_events row; both calls return the same result; one session at most |
| C7 | Owner creates a QR code from two browser tabs at the same instant | Exactly one valid code afterwards; the other was revoked or refused |
| C8 | Owner exits by card while a friend scans the EXIT code at another gate | Exactly one exit accepted; session closed once; EXIT code revoked or used, never both |
| C9 | Owner revokes a code while it is being scanned | Either the scan wins (code used, revoke finds nothing valid) or the revoke wins (scan rejected); never used_at and revoked_at together |
| C11 | sp_transfer_vehicle and sp_entry for the same vehicle at the same instant | Either entry wins and transfer is refused (open session), or transfer wins and entry finds the new row; never an open session on a RETIRED row |
| C13 | Two different requests with the same request_id at the same instant | One is processed, the other gets REQUEST_CONFLICT; one gate_events row, one session (Dec 22) |
| C14 | sp_transfer_vehicle and sp_register_vehicle for the same plate at the same instant | Sale succeeds, registration refused (plate already ACTIVE); no deadlock; one ACTIVE row, owned by the buyer (Dec 22) |
| C15 | Admin edits an unused policy while the first session is opened with it | Entry accepted; session and policy have the same limit; the edit wins (60) or is refused (30) (Dec 23) |
| C16 | Two guards issue a guest pass for the same new plate at the same instant | Both succeed; one vehicle row; exactly one ACTIVE pass, the other REVOKED: the latest issue wins, by design (Dec 23) |
| C17 | sp_exit waits for the vehicle lock while the entry commits, real clock (5 rounds) | Exit accepted; exit_time = entry_time; event_time = time of the request (Dec 23) |
| C12 | Overstay / expired-pass scheduled event runs while the vehicle exits | No OVERSTAY / EXPIRED_PASS alert for a session already closed; no deadlock (event locks vehicle → session like the procedures) |
| C12b | The job has found an open session and waits for the vehicle lock while the exit commits | No alert for the closed session; the other overstaying vehicles get theirs in the same run |

Lock order for every writer, procedures and scheduled events alike: vehicle row first, then session, then code / permit / pass. C1–C12 run through the gate simulator (many threads, many rounds) and check the invariants after each round.

## Time-dependent

| # | Scenario | Expected |
|---|---|---|
| T1 | DELIVERY enters (P3, 30 min); editing P3 is refused (used), so the admin replaces it with a 60 min policy; job runs at minutes 30 and 40 | OVERSTAY raised for the old session (uses snapshot 30) |
| T2 | Overstay job runs twice, and again after the alert is resolved | Still one OVERSTAY alert per session |
| T3 | Guest pass expires while vehicle is on campus | EXPIRED_PASS alert; exit with the pass still accepted |
| T4 | Policy window crossing midnight (22:00–06:00) at 23:59, 00:00, 05:59, 06:00 | Correct allow/deny at each boundary |
| T5 | Two ALLOW policies, same priority: DELIVERY any vehicle 30 min vs DELIVERY motorcycle at gate A 60 min; motorcycle enters gate A | Session gets the specific policy (60 min); car at gate A gets 30 min (checked already with policy_select.sql) |
| T6 | Student enters (session type STUDENT), later becomes FACULTY_STAFF; rerun last year's per-type report | Old session still counted as STUDENT |
| X2 | Exit that arrived before the entry committed | Accepted; exit_time = entry_time |
| X3 | DELIVERY session (30 min) at 30:00 and 30:01 | Overstay only at 30:01, in both views |
| T7 | Admin edits a policy used by sessions / deactivates it / edits an unused one | Edit refused; deactivate allowed (no longer matched); unused edit allowed |

## Security (Dec 22)

Owner: Security & Testing (Hoang Ngoc). Every row below is an automated test; the id in brackets is the test name in the file. `run_all_tests.sh` runs them all (suites 5-13).

| Area | What is checked | File |
|---|---|---|
| Gate bugs found in review (Dec 22) | request id reused for a different request [P6b, C13] | `test_procedures.py`, `test_concurrency_procs.py` |
| Append-only | UPDATE / DELETE on `gate_events` and `audit_logs` refused, also for root [C1, C2] | `test_audit.py` |
| Audit actor | root without actor → system actor (user 0) [A1]; active ADMIN → recorded [A2]; guard / owner / inactive admin / admin of an INACTIVE person / system actor as `@app_user_id` → write refused and rolled back [A3-A5]; `cf_admin` login without `@app_user_id` → refused [A7] | `test_audit.py` |
| Audit content | no `password_hash`, `phone_enc`, `card_uid_hmac` in the JSON, flags instead [B1-B3]; no row for an UPDATE that changes nothing [B4]; DELETE keeps the old row [B5]; refused change leaves no audit row [A6] | `test_audit.py` |
| Locked columns and editable lane direction | persons never VISITOR / DELIVERY [D1]; system actor locked [D2]; account person / role / username [D3]; card holder / UID / issue time [D4]; lane gate immutable and direction changes audited [D5]; person type names [D6]; ban shorten-only, delete only before it starts, same second included [D7, D8] | `test_audit.py` |
| Admin procedures | register vehicle (audit without plate secrets, refusals, banned plate on a RETIRED row, two admins racing on one plate) [V1-V5]; owner not assigned while the guest plate is banned [V6]; permit suspend / reactivate / revoke, REVOKED final, exit with a suspended permit refused but override works [P1-P4]; a sale audits each revoked permit [P5]; lift ban: in force → ENDED, not started / same second → DELETED, over → refused [B1-B4]; resolve alert once, guard or admin only [A1] | `test_admin_procs.py` |
| Guest pass limits | 7 days at most [N1]; an unused pass is cancelled, audited, refused twice or by another role [N2]; a used pass is not, and the vehicle still leaves [N3]; cancel and entry at the same instant, 20 rounds: exactly one wins [N4] | `test_admin_procs.py` |
| Parking policy | vehicle details [K1]; designated areas [K2]; one fee per report, one notice [K3]; 24-hour rule and periods [K4]; registered stays, on time, late or refiled [K5-K7]; dormitory exception only with the area recorded [K8]; exit between two job runs [K9]; electric-only taxis [K10]; guest vehicles follow the same rule [K11] | `test_parking_policy.py` |
| Caller = actor | each of the 13 procedures with a user parameter: `@app_user_id` NULL or another user of the same role → refused, database unchanged (CHECKSUM); right user → runs [M1-M3]; right id, wrong role → refused [M4]; gate procedures need no actor [M5]; replay of an override needs the same active guard [M6] | `test_actor_match.py` |
| Owner isolation | own ACTIVE vehicles only [O1]; own history only [O2]; guest-pass visits before registration hidden (FR11) [O3]; after a sale the seller keeps the history, the buyer does not see it [O4]; codes without HMAC [O5]; time window [O6]; another owner / a guard / no actor refused [O7] | `test_owner_isolation.py` |
| Least privilege | exact routine and table / column grants per role, nothing on internal routines, no server privileges [G1, G2]; procedures owned by the locked account `cf_definer` with exactly the planned rights [G3]; each real account does its job and gets a privilege error (1142 / 1143 / 1370 / 1227) for everything else [R1-R5]; login lookup only for active accounts of ACTIVE persons, never the system actor, same empty answer otherwise [L1, L2] | `test_permissions.py` |
| Connections, retry | next request never sees the previous user (pool reset on and off); an error with unread rows keeps the original error and a usable connection; half-done writes rolled back; committed writes audited; user 0 passed as 0 [C1-C5]; a lock wait timeout or deadlock is retried at most twice, a refusal never [D1-D3]; evidence of the "Unread result found" failure without `consume_results` [C6] | `app/test_connection_reuse.py` |
| Web | every page needs a login and the right role, read from the route list so new pages are covered [W1, W2]; forms from another site refused [W3]; admin adds and edits a person, wrong input refused [A1]; vehicle list sorting [A2]; permit and ban filters and sorting [A3]; plate search: a bad or unknown plate gives an empty list, no plate in a URL [A4]; pages of the three lists [A5]; malformed ids and numbers in a URL never give an error page [A6]; dashboards, filters and CSV [D1]; 7-day average, monthly, yearly and delivery totals against the tables [D2]; owner's QR code: shown once, opens the gate, cancel [O1]; login gives one answer for every failure [W4]; cookie flags, no caching [W5]; a disabled account loses access at once [W6]; user text escaped [W7]; no debugger, no database error text [W8]; guard scan, repeated form, override, guest pass, wrong input [G1-G5] | `app/test_web.py` |
| Crypto | bad / missing / reused keys stop start-up [K1]; plate, card and phone normalization and masking [N1-N3]; separate HMAC keys, random access codes [H1, H2]; AES-GCM round trip, format, unique nonces, tamper / wrong column / wrong key rejected, key rotation [E1-E4]; no plaintext in logs [S1] | `app/test_crypto.py` |
| Gate simulator | many threads, random lanes, unknown plates / cards, wrong direction, identical retries (replayed), request ids reused for another request (REQUEST_CONFLICT), same-vehicle races; afterwards the state invariants hold, every request id is logged exactly once and any unexpected error fails the run | `sim/gate_simulator.py` |

Each test file was also run against deliberately broken versions (e.g. `CURRENT_USER()` in place of `USER()`, password hash written to the audit JSON, the ADMIN check removed, the FR11 `permit_id IS NOT NULL` filter removed, an extra grant): every break was caught.
