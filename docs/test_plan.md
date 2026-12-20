# CampusFlow — procedure test plan (Dec 20)

Owner: Security & Testing (Hoang Ngoc), with Database (Quyen) writing each procedure.
Rule from CONTEXT.md §10: write these tests together with each procedure, not after.
Schema-level tests already pass: `test_constraints.sql` (41 rejections) and `test_concurrency_db.py` (DB backstop for the two race cases). The tests below go through the procedures, the same way the gate simulator will.

**Status (Dec 20):** implemented in `sql/test_procedures.py` (P1–P8, R1–R26, Q1–Q2, T4–T6, plus extra checks R9b, R9c, R28–R30, X1: 53 checks) and `sql/test_concurrency_procs.py` (C1–C11, C3b, C6b, R27; 50 rounds each, C1 / C6 / C8 / C10 / C11 also passed at 300 rounds). All pass on MySQL 8.0.46. Still to do with the scheduled events: C12, T1–T3; T7 is covered by `test_constraints.sql`. Run everything with `bash sql/run_all_tests.sh`.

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
| R8 | Code of vehicle B shown with plate of vehicle A | Rejected CODE_MISMATCH; presented_code_id = B's code, code_id NULL; counts as a failed scan for A |
| R9 | 5 failed scans for one vehicle (any code rejection: unknown, another vehicle's, wrong type, used, revoked, expired) | Code revoked; CODE_LOCKED alert |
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
| R24 | Guard tries to issue a guest pass for a banned plate | Issue procedure refuses |
| R25 | Banned vehicle already on campus goes to an OUT lane | Exit accepted (blacklist blocks entry only) |
| R26 | Owner revokes a code while the vehicle is on campus | Code revoked; session stays open until a real exit |
| R27 | Two admins issue overlapping permits for one vehicle at the same instant | Exactly one succeeds (vehicle row lock; trigger as backstop) |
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
| C10 | Two wrong scans at the same instant when failed_attempts = 4 | failed_attempts ends at 5, code revoked once, exactly one CODE_LOCKED alert |
| C11 | sp_transfer_vehicle and sp_entry for the same vehicle at the same instant | Either entry wins and transfer is refused (open session), or transfer wins and entry finds the new row; never an open session on a RETIRED row |
| C12 | Overstay / expired-pass scheduled event runs while the vehicle exits | No OVERSTAY / EXPIRED_PASS alert for a session already closed; no deadlock (event locks vehicle → session like the procedures) |

Lock order for every writer, procedures and scheduled events alike: vehicle row first, then session, then code / permit / pass. C1–C12 run through the gate simulator (many threads, many rounds) and check the invariants after each round.

## Time-dependent

| # | Scenario | Expected |
|---|---|---|
| T1 | DELIVERY enters (P3, 30 min); admin changes P3 to 60 min; overstay job runs at minute 40 | OVERSTAY raised for the old session (uses snapshot 30) |
| T2 | Overstay job runs twice | Still one OVERSTAY alert per session |
| T3 | Guest pass expires while vehicle is on campus | EXPIRED_PASS alert; exit with the pass still accepted |
| T4 | Policy window crossing midnight (22:00–06:00) at 23:59, 00:00, 05:59, 06:00 | Correct allow/deny at each boundary |
| T5 | Two ALLOW policies, same priority: DELIVERY any vehicle 30 min vs DELIVERY motorcycle at gate A 60 min; motorcycle enters gate A | Session gets the specific policy (60 min); car at gate A gets 30 min (checked already with policy_select.sql) |
| T6 | Student enters (session type STUDENT), later becomes FACULTY_STAFF; rerun last year's per-type report | Old session still counted as STUDENT |
| T7 | Admin edits a policy used by sessions / deactivates it / edits an unused one | Edit refused; deactivate allowed (no longer matched); unused edit allowed |
