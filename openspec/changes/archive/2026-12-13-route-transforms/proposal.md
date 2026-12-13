## Why

A flow today sends every destination the same stored record, unchanged. A real fan-out needs each
destination to get its own shape: the warehouse wants every field, the CRM wants three of them
renamed, a ledger wants one line per order item. And a record often needs a value from another
dataset (the customer's name on an order) that must not change halfway through a delivery or
between its retries. This change builds #49's build 6 for routes (issue 55): route transforms and
pinned lookups, on the in-memory engine and on the real one alike.

What people get: a developer writes a plain function per route that changes, leaves out or splits
records, or a function over a whole block as a table; deletes go through the same function, and
a record or piece the function no longer sends stays at the destination, and only a deletion at
the source or the function's `Delete()` deletes; a transform looks up another
dataset and every attempt of one delivery sees the same state of it, which the delivery records;
and `fcon check` warns when a transform's code changed but its version number did not.

## What Changes

- **Route transforms** (`@route.transform`): one change in, a change, a list of changes, `Skip`
  or `Delete()` out. `Skip` never deletes; `Delete()` deletes every piece the record was sent as. Run by the in-memory engine and, on workers, in the package host before `write`.
- **Table transforms** (`@route.transform_table`): one block as an Arrow table in, a table out.
- **Splitting**: each piece of a split record has its own change id (the source key and the
  piece's index), its own idempotency key, outcome and destination id; a piece that a later
  version no longer makes stays at the destination (owner, issue 55).
- **Deletes through route transforms**: the transform sees a delete with the key's last stored
  content; it may map the key or `Skip`, never split. `Skip` on a delete skips every stored piece.
- **`flow.route(name)`** returns a route so its transforms can be added; it exists already and
  is used as is.
- **Pinned lookups** (`ctx.lookup(name)`): a delivery pins each looked-up dataset's commit number
  on its first attempt and records it; retries and replays see the same state. A read pins
  the numbers its dataset transforms looked up on the version. The in-memory engine pins to its
  state at the run's start.
- **`transform_version` warning**: the catalog keeps a fingerprint of each transform's code;
  `fcon check` warns when it changed and the number did not.
- `docs/requirements.md` § 7: R4.1 and R4.3 marked built (convention 18).

## Capabilities

### New Capabilities

- `route-transforms`: each route changes, leaves out or splits records, one at a time or a block
  at a time; deletes and split pieces reach the destination correctly; a transform looks up
  another dataset, and a delivery uses one state of it throughout.

### Modified Capabilities

- `project-commands`: the check warns when a transform's code changed without a new transform
  version.

## How we will know it is broken

- **Logs** (with the tenant and the job id, never a record's content or key): a route transform's
  error with its route and the error's kind; each lookup pin made on a delivery or a version, with
  the dataset and commit number; each block's pieces deleted by `Delete()`, by count.
- **Measures:** the delivery's existing counts include pieces (applied, refused, already current);
  nothing new to measure.
- **Alerts:** none; a failing transform fails its delivery, which the existing failed-delivery
  path already shows.

## Impact

- Code: `fcon_sdk.declarations` (`transform_table`), `fcon_sdk.engine` (route transforms, splits,
  piece deletes, lookups in the in-memory engine), `fcon_sdk.boundary` (route transforms and
  lookups in the host's deliver), `fcon_sdk.catalog` (transform code fingerprints),
  `fcon_server.hosting` and `fcon_server.worker` (answering lookups at the pinned commit number,
  during reads and deliveries), `fcon_server.delivery` (pieces and piece deletes), `fcon_cli`
  (`fcon check`'s warning).
- Database: one expand-only migration: the lookup pins of a delivery and of a version.
- Docs: `docs/requirements.md` § 7, `docs/architecture.md` if the lookup path changes its picture.
- **Not in this change:** derived datasets (`Query`, R4.4), moved to issue 56 with SQL transforms,
  since their SQL runs in DuckDB, which 56 brings (owner, issue 55). The mass-delete guard is
  issue 103.
