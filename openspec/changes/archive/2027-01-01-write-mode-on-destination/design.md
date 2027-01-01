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

## Build 11: the approval gate's leftovers and the double send

Agreed with the owner on issue 202, 29-Dec-2026 (group 5, items 12 to 14, and item 10). The choices below
are this change's own.

### 5. A replacing route with a parent is refused by `Route`, and by the switch for a version published before

`Route` refuses `replace_slice` with a parent (`slices-with-parent`), as it refuses a route over a table
with one, so `fcon check`, a catalog written and a test run all say it. A version published before has
it in its catalog only: the switch's readiness (`switch_readiness.problems_of`) lists it as a problem,
so the switch and its preview refuse it with the same fix. Reading the code for what went only with the
combination found none: a block marked whole only when nothing was left out also covers records the
route holds newer, and a child released from a slice's state is read from it the same way when a
superseding delivery sent that state. Those stay, and so do their tests.

Rejected: keeping the combination and sending a slice's children in its replacement, which would
make a child go before its parent.

### 6. The check before sending an approved replacement compares every field the replacement clears

`since_approved` takes `clears_absent`: on a route that replaces slices, a field of the destination's
record the change does not send is cleared by the write, so every field the approver saw or the
destination has now is compared, a missing one as empty. The server's approved sending and the
engine's pass their route's `replaces_slices`. A change held again says what it always says,
`CHANGED_SINCE`, with the destination's record now. The DuckDB and Postgres slice replacers read back
every column of a row, not only those the change sends (Codex's review): the replacement writes the
whole row, so its columns are the route's to show.

### 7. Records behind a group are taken out before the block judged is shaped

A record that follows a waiting group is found only once its block is shaped, since the group is
matched on the shaped record. When any is found, the block is shaped again without them, until no
record more falls into a waiting group (each pass takes one out, so it ends), and that shape is judged
and its digest kept; the send shapes the same records, so a table transform sees the
same rows both times. The records taken out are judged when they are released, as today.

Rejected: forbidding table transforms that look at other records, which blocks cut by size already
make fragile, and no check can see.

### 8. An entry whose record the route has at its version is closed; Send again does not send it twice

- When a block's answer takes a record at commit C, an open set-aside record of that key on the route,
  at commit C and set aside by another delivery, is closed `resolved`, with the reason "already
  delivered"; one older than C is `replaced`, as today. Only a record the block sent whole closes it:
  not one a piece of which the block refused or held for approval, and nothing a released delivery
  takes, since it may carry only some pieces of a record (an approved piece, say).
- So Send again is no longer offered for it: the page offers it only on an open entry. Send again
  itself asks nothing more; a check there would guard a state the close above already prevents.
- A released delivery that ends applied with an entry still `retrying` closes it `resolved`, with the
  reason "the route sends nothing for it" (transforms that skip it, say). Nothing is then left retrying
  (convention 19). A newer version of the record can't have gone first: it waits behind the released
  delivery, and one that went before the entry was sent again replaced it.

Idempotency keys stay one per delivery, block and piece. The reason goes in the record's `reason`, as a
dismissal's does; the audit record keeps the one before. No migration.

## Risks

- A `replace_slice` route now replaces because its operation does. The tests that pin a replacement
  (the engine's, the server's delivery tests, the connectors' and the acceptance scenarios) must pass
  with the route's argument removed, since that is the one behaviour the mode switches.
- Build 11 removes a way to write a flow: a route that replaces slices with a parent. Nothing in use
  has one (the product is not in use yet); a version published with one is refused at its switch.
- Undone by reverting the PR: no data changes shape.
