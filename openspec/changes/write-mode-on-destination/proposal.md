## Why

How a route writes, updating by key, replacing a slice or appending, is said twice today: once by the
destination, whose operation is called `upsert`, `replace_slice` or `append`, and again by the route's
`write_mode`. Nothing checks that the two agree, so a route that says `replace_slice` to an `upsert`
operation, or the other way round, is found only when a delivery fails. The owner decided on
29-Dec-2026 (issue 209, candidate 4, build 6) that the write mode is said once, on the destination.

What people get: a flow author picks an operation and nothing else; a connector author says once how
their destination writes; and a destination that doesn't say is refused when the code is checked,
with what to add, instead of writing the wrong way.

## What Changes

- **A destination says how it writes:** `write_mode = "upsert"`, `"replace_slice"` or `"append"`. The
  three operations of the DuckDB and Postgres connectors, the HTTP connector's and the flow library's
  test destinations say theirs; a connector package lists each operation's mode.
- **BREAKING:** `Route` no longer takes `write_mode` or `dedupe_key`; a route writes as its destination
  does. `dedupe_key` goes altogether (the owner, 1-Jan-2027): an appending destination is repeat-safe in
  its own way, as its `repeat_safe` says.
- **Refused:** a destination that doesn't say how it writes, with what to add, when the code is
  checked (`fcon check`, a catalog written, a test run).
- The hub is unchanged: it reads the route's mode from the catalog, which now takes it from the
  destination.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `flow-library`: a destination says how it writes, and one that doesn't is refused.

## Impact

- `fcon_sdk`: `connectors.Destination`, `declarations.Route`, `catalog`, `kit.parts.Operation`, the
  test destinations and the contract suite; the DuckDB, Postgres and HTTP connectors; their READMEs and
  the docs that show a route's write mode.
- Every destination class in the tests, examples and acceptance projects says its mode.
- How we will know it is broken: nothing new runs unattended. A destination that says nothing is
  refused with its fix; the route's page still shows its write mode.
