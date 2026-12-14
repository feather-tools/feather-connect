## Why

A flow often serves many sites of one kind, here stores, and they differ: each store has its own
schedule, may run a different source system, and must still receive data that has no notion of a
store, such as prices. #82 runs only datasets that aren't sliced, because a source can't list its
slices. This change (issue 94, design agreed with the owner on 7-Dec-2026) makes the slices known
up front, from a table in the flow package.

What people get: one flow reads every store's sales, each store through its own connection and on
its own schedule, each sealed and delivered per store (R3.4); one price version reaches every
store's system, and a store whose system is down holds back only its own delivery (R6.10).

## What Changes

- **A table of slices in the flow package.** The developer lists the rows in code, versioned with
  it: each row a slice's name (`store-01`), the source it reads through, the destination it receives
  through, and its schedule. Example:
  `stores = fc.Slices("store", [fc.Slice("store-01", source=PosA("pos-a-store01"), destination=PosAPrices("pos-a-store01"), schedule="5 * * * *"), ...])`.
- **A dataset read from the table** (`fc.Dataset("sales", source=stores, ...)`) is split by the
  table's field: one slice per row, known before any read. Each record read through a row's source
  belongs to that row's slice; the hub writes the field (`store`) on it. #82's planning error goes
  away for such a dataset; a dataset split some other way (by day, by value) still fails its plan,
  as its slices still can't be listed.
- **Each slice reads through its own row's source**, so stores on different source systems work in
  one flow.
- **Each slice runs on its own schedule.** The scheduler (#44) makes one timetable per row: a run of
  one slice at each of its times, with its own overlap and catch-up. A row with no schedule takes
  the flow's. A run started by hand covers every slice.
- **A route can fan out over the table.** `fc.Route(stores, name="store-pos")` becomes one route
  per row (`store-pos-store-01`, ...), each to that row's destination. Each is its own route in the
  ledger (#36), so one store's outage holds back only that store, and each retries alone. #55's
  rule holds per route: `Skip` never deletes.

Not in this change: the dashboard's row per store (#86, #87 show flows and routes; each store's
route and slice are already listed apart); editing the table from the dashboard (M1.1); settings
and secrets per row (no connector settings reach a worker yet, issue 94 needs none); the
mass-delete guard (#103).

How we will know it is broken: the scheduler's line per start under `fcon.scheduler` names the
slice; a plan that can't list a dataset's slices fails with its reason; a store's delivery failing
shows in `fcon deliveries` under its own route. No new alert.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `flow-library`: a table of slices; a dataset read from it; a route fanned out over it.
- `running-work`: a run per slice on the slice's schedule; each slice read through its row's source.
- `deliveries`: one store's outage holds back only that store's delivery.

## Impact

- Code: `fcon_sdk` (`Slices`, `Slice`, the dataset's source and the route's fan-out, the catalog's
  definitions, the host's read and the in-memory engine); `fcon_server` (the plan of a table's
  dataset, the scheduler's entries per slice, the run's slice).
- Data: one migration: the run's optional slice, and the scheduled-run key with the slice in it
  (design decision 3).
- Tests: inner tests; acceptance scenarios with three stores on two source systems.
- Docs: `docs/architecture.md`, `docs/requirements.md` § 7 (R3.4, R3.21).
- Undoing it: the migration adds a column and keeps a scheduled run unique per flow, slice and
  time; a server of the previous version runs flows without a table as before.
