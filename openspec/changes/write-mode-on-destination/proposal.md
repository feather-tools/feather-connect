## Why

How a route writes, updating by key, replacing a slice or appending, is said twice today: once by the
destination, whose operation is called `upsert`, `replace_slice` or `append`, and again by the route's
`write_mode`. Nothing checks that the two agree, so a route that says `replace_slice` to an `upsert`
operation, or the other way round, is found only when a delivery fails. The owner decided on
29-Dec-2026 (issue 209, candidate 4, build 6) that the write mode is said once, on the destination.

Build 11 joins this change (the owner, 1-Jan-2027: builds 6 and 11 in one pull request). It closes the
approval gate's leftovers and the double send, as agreed on issue 202 on 29-Dec-2026 (group 5 and item
10): a route that replaces whole slices and waits for a parent loses records, an approved replacement can
clear a field changed since its approval, a table transform can fail a delivery for good while a group
waits, and Send again can send a record the route already has, or leave an entry retrying for ever.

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
- **Build 11, refused:** a route that replaces whole slices and waits for a parent, when the code is
  checked, saying to update by key or leave out the parent; a version already published with one is
  refused at its switch. The code and tests that exist only for that combination go (#202 item 12).
- **Build 11, held again:** an approved replacement of a slice whose destination changed, since the
  approval, a field the replacement would clear (#202 item 13).
- **Build 11, judged as sent:** records that wait behind a group are taken out before the delivery is
  judged, so it is judged and sent as the same block (#202 item 14).
- **Build 11, Send again:** a set-aside record the route got since, at the same version, is closed as
  already delivered, and Send again closes it at once instead of sending it twice; a record sent again
  that the route sends nothing for is closed, never left retrying (#202 item 10). Idempotency keys stay
  one per delivery, block and piece.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `flow-library`: a destination says how it writes, and one that doesn't is refused; a route that
  replaces whole slices doesn't wait for a parent.
- `deliveries`: a set-aside record the route already has is closed as already delivered.

## Impact

- `fcon_sdk`: `connectors.Destination`, `declarations.Route`, `catalog`, `kit.parts.Operation`, the
  test destinations and the contract suite; the DuckDB, Postgres and HTTP connectors; their READMEs and
  the docs that show a route's write mode.
- Every destination class in the tests, examples and acceptance projects says its mode.
- Build 11: `fcon_sdk.declarations.Route`, `core.gate_approved`, the engine's gate and approvals; the
  server's switch readiness, delivery gate, approved sending, recording and resending; `docs/runbook.md`.
- How we will know it is broken: nothing new runs unattended. A destination that says nothing is
  refused with its fix; the route's page still shows its write mode.
