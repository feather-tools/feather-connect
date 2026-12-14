## Context

Issue 94's agreed design (owner, 7-Dec-2026): a table in the flow package lists the stores; slices
come from it; each slice reads through its row's connection and runs on its row's schedule; a
route can fan out over it, each store its own ledger entry. Already built: slices stored per
dataset (`fcon.partition`), plan, read, seal and deliver tasks on workers with one slice per
unsliced dataset (#82), the scheduler's timetable per *schedule entry* (#44, ADR 0035), the ledger
per route and slice (#36), and `Skip` that never deletes (#55).

A connector is built in code with names (a connection's), never a password. Since #105 (merged
into this change on 14-Dec-2026) a connector may name a `connection` whose settings and secrets
the operator sets on the server, and a worker hands a task its connector's connection's values.
A row's source is the store's connector, so a slice is joined to its row's connection:
`connections.named.of_slice` puts the row's source in the dataset's place, and the read task
(`worker/reads.py`) hands that connection's values; `uses` makes a table dataset one use per row
(`shop.sales (store-01)`), so `fcon connections` lists each store's connection, and
`fcon connections test store-02` tests that row's source, the host picking it by the slice it is
handed. A fanned route already has its row's destination as its own.

```mermaid
flowchart LR
    table["Slices('store')<br/>store-01: PosA · PosAPrices · :05<br/>store-02: PosB · PosBPrices · :10"]
    table -- "a slice per row" --> sales["Dataset sales<br/>source=stores"]
    table -- "a route per row" --> fan["Route(stores, 'store-pos')<br/>→ store-pos-store-01, -02"]
    sched["scheduler (#44)<br/>an entry per flow and row"] -- "run of one slice" --> plan["plan task"]
    plan -- "read + seal of that slice" --> host["host: the row's source"]
    prices["Dataset prices"] --> fan
    fan --> ledger[("ledger (#36)<br/>a delivery per route")]
```

## Goals / Non-Goals

**Goals:** the acceptance case of #94: three stores, two source systems, schedules at :05, :10
and :15; each store's sales read, sealed and delivered per store; one price version to every
store, with one store's outage holding back only its own delivery.

**Non-Goals:** the dashboard's row per store (#86, #87); editing the table from the dashboard
(M1.1); settings and secrets per row (none reach a worker yet); listing slices of a dataset split by
day or value (its plan still fails); the mass-delete guard (#103).

## Decisions

### 1. The table is plain data in code: `Slices(field, rows)`, each `Slice(name, source, destination, schedule)`

`fc.Slices("store", [fc.Slice("store-01", source=..., destination=..., schedule=...), ...])`. A
dataset whose `source` is the table is split by `ByValue(field)`; giving it a `partition` too is
refused. A route whose destination is the table is fanned out (decision 4). A row's `source`,
`destination` and `schedule` are each optional; the use that needs one refuses a row without it,
naming the row. Row names follow the catalog's name rule.

- Rejected: a file (CSV, TOML) beside the code. Connectors are Python objects; a file would need a
  registry of connector classes by name, more to build and to explain, for no gain before the table
  is edited from the dashboard (M1.1).
- Rejected: a table of free columns (`{"pos_connection": ...}`) with the dataset picking a column.
  More flexible, but the trial needs one source and one destination per store; a column is added
  when a second is needed.

### 2. A record read through a row's source is that row's: the hub writes the field

The host sets the table's field (`store`) on each record a row's source yields, to the row's name,
before the record is checked and sliced. A record that carried another value gets the row's.

- Rejected: trusting the record's own field. A source that leaves it out, or spells it otherwise,
  would land records in a slice no row reads, and a complete read of one store would delete
  another's records.

Keys must be unique across the table (owner, 13-Dec-2026: no store prefix in keys; a duplicate key
across stores is set aside). A record whose key another row's slice already holds is set aside
with "key 1001 is already store-01's; make keys unique per store, e.g. a key field that includes
the store", under the dataset's `on_invalid` (set aside, or the read fails); it never moves the
other store's record or overwrites it. The read refuses it when record state already shows the
other row's (the read looks every key up anyway); the seal refuses it again under the sealing
lock, for two stores read at once before either sealed; seals of a table's dataset take one more
lock, on the dataset, before their slices', so they run one at a time and two stores sealing one
new key can't both find it new. A key counts as another store's only while that store's row is
still in the table: a key of a removed or renamed row moves to the store that reads it, as before. So
does a key stored before the dataset was read from a table, in a slice with no row (`{}`, a day).
A refused record is not counted as read (a version's records read stay added, changed and
unchanged); the version counts it apart (`records_refused`, one new column with a default), so a
complete read that kept nothing because other stores hold every key it read is refused as empty,
saying so. The in-memory engine does the same, the
first row read keeping a key two rows give in one run.

The key is read before dataset transforms run, and a transform that changes it is refused, so a
combined key is built by the source, from the slice it is asked to read: `sale_ref =
f"{partition.values['store']}-{sale_id}"` (`store-01-1001`) with `key="sale_ref"`; a test runs
this example. A child dataset (a sale's lines) links through the same combined key in its link
field.

- Rejected: prefixing every key with its row (`store-01:1001`). Lookups, destination keys, parent
  links and `fcon data` would all show and need the prefixed key.

### 3. A run may be of one slice: `run.slice`, and the scheduled-run key with it

The migration adds `fcon.run.slice jsonb` (optional: the slice's values, `{"store": "store-01"}`),
and replaces the unique index `run_scheduled (tenant_id, flow_id, scheduled_at)` by
`(tenant_id, flow_id, (coalesce(slice, '{}')), scheduled_at)`, made first under a new name, so two
stores scheduled at the same minute each get a run. The plan of a run with a slice plans that slice
only; a run with none (by hand) plans every row's slice, each with its own read and seal. A seal task
waits for, and seals, only the reads of its own slice, so one store's slow read holds back no other
store's seal.

The old index is dropped in the same migration. That is a removal, which convention 15 defers;
this one is safe to take now because it removes no data and loosens nothing the previous version
relies on: its starts have no slice, so the new index keeps them unique per flow and time, and its
`ON CONFLICT DO NOTHING` names no index. Checked in the code review.

- Rejected: one flow per row in the catalog (`store-sales-store-01`). The scheduler would need
  nothing new, but the routes, which belong to one flow, would be repeated per store, and the
  owner's "one flow with a row per store" would be lost.
- Rejected: a second, slice-only unique index beside the old one. Two stores at one minute would
  still collide on the old index.

### 4. Fan-out is expanded in the code: a route per row

`Flow` turns `Route(stores, name="store-pos")` into one `Route` per row, named
`<route>-<row>` (checked against the name rule), to the row's destination, sharing the route's
transforms, write mode and priority. From there on each is an ordinary route: its own ledger entry
per version, its own holds, failures and retries, and #55's `Skip` per route. Nothing in the server
changes for fan-out.

The rows' routes share the table route's transforms, so a transform is attached to the table route
only: attaching one to a row's route (`store-pos-store-01`) is refused, because a `Skip` or
`Delete()` meant for one store would reach them all; a transform for one row checks the row
there. A route fanned out over any table, in a flow whose dataset is read from a table, is refused
(every store would get every store's records; comparing the tables themselves would let a second
copy of the same rows slip past), and so are `renamed_from` and `parent` on a route over a table: one old
name, or one parent route, cannot stand for every row's route (adversarial review, round 1).

- Rejected: one route with a delivery per row in the ledger. The ledger's key, order and holds are
  per route and slice; a row inside a route would touch all of them.

### 5. The scheduler's entries: one per flow, or one per row of a table's flow

The catalog's flow item lists its table's rows (`"slices": [{"values": {...}, "schedule": ...}]`).
`scheduled_flows` gives one entry per row and one per unsliced flow. A row's schedule in force is,
later winning: the code's flow schedule, the row's own, then an operator's flow schedule (the
owner, 13-Dec-2026: the table gives each store's default schedule; an operator's overrides it, and
removing the override goes back to the code's value). The owner's general rule (13-Dec-2026): a value the code sets is the default, an operator may
override it, and clearing the override (`fcon settings clear <flow> schedule`, which exists)
brings the code's value back, here each row's own schedule. `fcon settings show` of such a flow gives each row's schedule in
force, as `schedule (<row>)`, with its source (`code`, or `operator` with who and when). An
operator's schedule per row is not built: the settings layer knows a fixed list of setting names
per kind, so one per row needs a new kind of name, checked against the flow's rows, and the
scheduler reading it; it waits for a need (M1.1 edits the table from the dashboard). Where a timetable resumes and which runs are still going are read for the entry's slice; the
rest of the tick is unchanged. A row's schedule is checked like a flow's when the package is
declared. The flow's `on`, pause, overlap and catch-up settings apply to every row.

### 6. The host reads through the row's source

The read request already carries the slice's values; the host picks the row whose name is the
value and reads through its source. The in-memory engine (`fcon test`) does the same for each row.

## Risks / Trade-offs

- A run by hand reads every store at once: many reads for a long table. Each is its own task and
  workers take them in turn. → Accepted for the trial's few stores.
- A row removed from the table: its slice's stored versions stay; it is no longer planned or
  scheduled. Its fanned-out route leaves the code like any removed route. → As today for removed
  code.

## Migration Plan

Two migrations: decision 3's, and `version.records_refused` (decision 2), a column with a default. Undo: the previous version runs on the new data; a flow with a table
fails to plan there, as before this change.

## Threats

A row's connector is code, reviewed with the package; no secret is added or shown. The hub writes
the slice field (decision 2), so a source can't place records in another store's slice. Tenancy is
unchanged: runs, tasks and deliveries carry the tenant as before.
