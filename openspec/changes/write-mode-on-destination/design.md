## Context

The owner decided on 29-Dec-2026 (issue 209, candidate 4): the write mode is said once, on the
destination; `Route` no longer takes `write_mode` or `dedupe_key`; `fcon check` refuses a custom
destination that doesn't declare its mode, saying what to add; careful tests for `replace_slice`. Only
`replace_slice` changes what the hub does (a delivery of the slice's whole state, waiting whole for
approval, a moved record leaving its old slice); `append` and `upsert` write through their connector.
This change's own choices are below.

```mermaid
flowchart LR
  dest["Destination<br/>write_mode"] --> route["Route.write_mode<br/>(read from it)"]
  route --> engine["In-memory engine"]
  route --> catalog["Catalog: route item's write_mode"]
  catalog --> hub["Hub: replaces_slices"]
  op["Connector package operation"] -- "lists its destination's mode" --> catalog
```

## Decisions

### 1. The mode is an attribute of the destination, as `repeat_safe` and `deletes` are

`Destination.write_mode` is `"upsert"`, `"replace_slice"` or `"append"`, None where it is not said. A
class says it once; an instance may set it in `__init__`, as the HTTP connector sets `repeat_safe`. The
route reads it (`Route.write_mode` becomes a read-only property), so the engine and the catalog keep
asking the route. A connector package's operation lists its destination's mode in the catalog.

Rejected: an argument of the kit's `Operation`, which leaves a destination written without the kit
nowhere to say it; keeping the route's `write_mode` and checking it agrees with the operation, which
still says it twice.

### 2. The route refuses a destination that doesn't say, where every other destination mistake is refused

`_check_destination`, which already refuses a destination that doesn't say how it is repeat-safe, also
refuses one with no write mode, with the code `no-write-mode` and the fix "Set write_mode to one of
upsert, replace_slice, append." So `fcon check`, writing a catalog and a test run refuse it alike; the
check shows it as an error finding, as it shows any refused declaration.

Rejected: a finding of `fcon check` only, with "upsert" taken by default elsewhere: code run without a
check would write one way and be checked as another.

### 3. The hub and stored catalogs are unchanged

The route's catalog item keeps its `write_mode` key, filled from the destination, so the server, which
reads `definition ->> 'write_mode'`, and its tests need nothing. No migration.

### 4. No `dedupe_key`: an appending destination is repeat-safe in its own way

Nothing read a route's `dedupe_key`; the DuckDB and Postgres `append` skip a repeat by each change's
idempotency key in their record of changes (ADR 0042). The owner chose on 1-Jan-2027 (issue 209, option
A): `dedupe_key` goes, and an appending destination says only `write_mode = "append"`. A change that
arrives twice is the connector's concern, as its `repeat_safe` says; one row per key is `upsert`.

Rejected (option B): skipping a record whose field value the table holds already, which would keep the
oldest version and drop newer ones (convention 20); (option C) keeping it as a declaration nothing
uses.

## Risks

- A `replace_slice` route now replaces because its operation does. The tests that pin a replacement
  (the engine's, the server's delivery tests, the connectors' and the acceptance scenarios) must pass
  with the route's argument removed, since that is the one behaviour the mode switches.
- Undone by reverting the PR: no data changes shape.
