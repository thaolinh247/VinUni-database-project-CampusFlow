# Parking policy implementation

Source: the user-provided `parking policy.pdf`, a VinUniversity notice effective 4 January 2027.
The implementation is an additive database upgrade; existing vehicles, sessions, gate events,
policy history and audit rows are retained.

## Operational mapping

- `parking_areas` contains designated car, motorbike, EV, EV charging and dormitory parking
  categories. Guards assign an area to an open session. The database rejects a car/motorbike
  mismatch, a non-electric vehicle in an EV/charging area, and an unverified resident in the
  dormitory lot.
- The Admin vehicle form records electric status, campus service type, manufacturer battery
  type and compatible charger type. After 4 January 2027, gate entry rejects vehicles marked
  as a taxi, motorbike taxi or ride-hailing vehicle when they are not marked electric.
- `persons.dormitory_resident` is Admin-verified and is allowed only for people whose type is
  STUDENT. The exception applies only when the current parking-area assignment is DORMITORY.
- Guards can file a long-stay registration for a known vehicle and planned entry/exit. It is
  linked automatically to the gate session when the vehicle enters from two hours before the
  planned entry until the registered exit. While no visit has used it, filing again replaces its
  dates (the old dates stay in `audit_logs`).
  The latest filing time is one weekday before the 24-hour threshold. Saturday and Sunday are
  excluded. The notice does not define public holidays, so no holiday calendar is applied.
- The scheduled `sp_job_parking_violations` procedure records one unregistered-overstay row
  after the allowed time and one more for each additional 24 hours. It skips verified resident
  students currently assigned to the dormitory lot. The `(session, violation type, period)` key
  makes scheduled inserts idempotent. The same check runs when a vehicle exits, so a vehicle that
  leaves between two runs of the job is recorded too. A resident whose parking area has not been
  recorded is not exempt.
- Guards record each observed improper-parking instance separately. Fees are snapshotted at
  VND 120,000 for cars and VND 50,000 for motorbikes; each row names the Student Support Fund.
  Violation and registration history cannot be deleted. Relocation time and cost are recorded
  by an Admin only after a Guard has recorded an owner notice.
- Car contact numbers come from existing encrypted person or guest-pass phone fields. They are
  decrypted only for the Guard page. A missing number is shown as missing; no phone number is
  copied into the new tables or audit JSON.
- The policy notice and zone map are available to signed-in roles. It covers the campus speed
  limit, pedestrian priority, no phone use while driving/riding and no driving after drinking.

## How we read the notice

- **It covers every vehicle.** The only exception it names is resident students' vehicles in the
  dormitory lot, so visitors and delivery drivers follow the same 24-hour rule. A guest who will
  stay longer can be registered in advance like any other vehicle.
- **A violation "may" incur a fee.** The system records each violation and its fee. Whether the fee
  is collected is the university's decision, made outside the system.
- **"At least 1 working day in advance"** does not say in advance of what. We count back from the
  moment the 24 hours run out, so on a working day a stay can be registered up to the planned entry.
  A stricter reading would count back from the entry; it would change one line of
  `sp_register_long_stay`.
- **Gates.** The map marks five gates and does not say which are open. The seed data has the two
  gates we use; an Admin can add the others without a schema change.

## Limits of automated checks

The signs in the notice also show accessible, bicycle and electric-bike parking. These are not
modelled: the system covers cars and motorbikes, and does not record who may use accessible spaces.


The notice does not provide an EV battery/charger compatibility matrix or identify each zone by
a physical database identifier. The app stores the manufacturer's expected battery and charger
types and records the general zone categories shown on the map, but it cannot verify a physical
charger connection. Guards still confirm the physical sign, parking position, phone display and
traffic-safety behavior. The notice does not specify a fee for phone use, drinking or speeding;
the fee ledger therefore covers improper parking and unregistered overstays only.

New vehicle classifications default to non-electric and no campus service so historical rows
are not reinterpreted. Admins must classify existing campus taxi-service vehicles before the
effective date for the electric-only gate check to cover them.

## Upgrade order

For a fresh setup, `setup_demo.py` uses this dependency order. For an existing database,
install the same relevant components in this order:

1. `sql/schema.sql` and `sql/seed_minimal.sql` only for a fresh database; never run `schema.sql` against existing data.
2. `sql/triggers.sql` (base audit actor and helper functions)
3. Phase A of `sql/parking_policy.sql` using the migration runner.
4. `sql/procedures.sql`, then `sql/jobs.sql`, then `sql/views.sql`.
5. `sql/roles.sql` after referenced procedures/views exist.
6. Existing account/demo/history setup and `sql/indexes.sql`, where applicable.
7. `sql/events.sql` separately after its routine dependencies exist.

The project also rebuilds core procedures, triggers and views before this file in
`setup_demo.py`. Do not run `schema.sql` against a database with data; it drops and recreates
the database.

For the Phase A schema/data migration, use `python sql/apply_parking_policy.py preflight`
to inspect state without writes, then `python sql/apply_parking_policy.py apply`. It has no
migration ledger: live schema and seed values are authoritative. An interrupted run can be
repeated; exact target operations are skipped and remaining absent operations are applied.
Partial or mismatched ALTER/table/seed states stop for manual review. Procedures, triggers,
views, definer grants, roles and events are not run by this Phase A runner and still require
their separately ordered installation steps. Rollback after policy records exist is not
automatic or safe because it would remove historical registrations, assignments and violations.

Phase B grants `TRIGGER` on its six subject tables to `cf_definer` because the policy triggers
execute with that account as their explicit definer. It also grants only the table/column
privileges required by the policy routines and audit triggers; base read and audit-log grants
come from `procedures.sql`.

Fresh installation uses `python setup_demo.py` only on a clean target database and a MySQL
server without managed accounts or roles (`cf_definer`, `cf_guard`, `cf_owner`, `cf_admin`,
`cf_analyst`, `cf_auth`, `r_guard`, `r_owner`, `r_admin`, `r_analyst`, `r_auth`). Setup checks
these before mutation and fails closed if metadata access is unavailable. `--reset` is
destructive: it skips this check, drops the database with all its data and rebuilds the managed
accounts and roles too. The currently deployed database has Phase A,
Phase B and the parking event deployed; do not rerun setup or the combined migration there.
Deploy Phase A, Phase B and the parking event separately for existing-database work. Do not
casually rerun `roles.sql` or `events.sql`; the parking event is in `parking_policy_events.sql`.
