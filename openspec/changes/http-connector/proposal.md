## Why

Most systems a flow meets answer JSON over a web API. Today each needs a connector written for
it, even when all that differs is a path, a key and how pages follow each other. This change
(issue 210, R13.3, milestone M1) adds one connector, `fcon-connector-http`, that a developer
points at any simple JSON web API with a few lines in the flow. It comes before Zakya (#123),
which reuses the shared parts.

What people get. A developer says in the flow where the records are, their key, how pages follow,
how changed records are asked for and how one record is fetched; and, for writes, how a repeated
call does no harm. An operator sets the address on the Connections page and chooses how each side
signs in: no sign-in, an API key, a user and password, or OAuth2 (by client details or a refresh token). The page asks only for what the
chosen kind needs. A test system and a production system may sign in differently, and the flow
stays the same.

## What Changes

- **The package** `fcon-connector-http`, in `packages/connectors/`, shown as "Connector for JSON
  web APIs" (design point 1). One general stream and one general operation, both named `records`.
- **Reads** (points 3 and 4): a path with its parameters, where the records are, the key, and one
  of four named ways pages follow (page number, offset, cursor, a link to the next), or a
  function of the flow's own. Changed records since a time, read again over an overlap, or the
  whole list. One record by its id. A mark that says a record is deleted. A read is whole or it
  fails, and it can't loop.
- **Writes** (point 5): create, update and delete, one record per call. The flow says how a repeat
  does no harm: set by id, an idempotency key, an external id, or search first. A route that says
  none is refused.
- **The operator's choice of sign-in** (point 2): a connector package may offer several kinds, and
  the operator picks one for each side. The kit's signed-in calls send an API key or a user and
  password as they send an OAuth2 token today: only to the side's address, over https, never
  following a redirect elsewhere. ADR 0057.
- **The Connections page**: a card for each side, and one form that keeps the kind, the address
  and the values together. `fcon connections` sets the same values one at a time.
- **A record missing from a list is kept.** The agreed design deletes one after asking the API for
  it by its id. The hub learns to ask in #206, which is not built yet, so until then nothing is
  deleted for being missing (convention 21). The flow already gives the path for one record, so
  the comparison is switched on with #206 and no flow changes. Records the API marks as deleted
  are deleted now. `fcon check` warns when a flow gives no path for one record.

Not in this change: many records in one call; GraphQL; OData; an OAuth2 "Connect" button; a form
or a file language to build connectors with; asking the source before a delete, which is the
hub's part (#206), and a poll beside a scheduled comparison on one dataset (#207).

How we will know it is broken: a read or a delivery that fails names the connection, the path and
the status, never a key, a password, a token or a record's value. A read stopped for repeating a
page says which page. A side whose sign-in is not complete fails its work before any call, saying
what to set. No new metric or alert; `docs/runbook.md` gets entries for a refused key, a repeated
page, and records found in the wrong place.

## Capabilities

### New Capabilities

- `sign-in-choice`: an operator chooses how each side of a connection signs in, among the kinds
  its connector package offers, and the hub sends what was set only to the side's address.
- `http-connector`: a developer reads and writes a JSON web API by describing it in the flow.

### Modified Capabilities

- `connections`: the work of a side whose sign-in an operator chose is never given the key or the
  password; the hub sends it with each call.

A connection whose package has one fixed kind of sign-in behaves as it does today.

## Impact

- Code: a new workspace member `packages/connectors/fcon-connector-http`; `fcon_sdk.kit` (the
  choice of sign-in, a write's way of repeating taken from the flow); `fcon_sdk.boundary` (signed-in
  calls by key and by user and password); `fcon_server.connections`, the connection's page and its
  form; `fcon_server.catalog` (the choice checked when recorded); `fcon_cli` (the check's warning,
  local runs). The engine and delivery code are not changed (#206 is changing them).
- Data: no migration. The kind chosen is one more setting of the side.
- Tests: a stub shop API in the acceptance suite. The simulator app is not changed, since #144's
  open pull request changes it.
- Docs: the package's README with a flow from start to finish, `docs/architecture.md`,
  `docs/runbook.md`, `docs/requirements.md` § 7 (R13.3).
- Size: one PR, well over the usual 600 lines (owner, 26-Dec-2026: reads and writes together).
- Undoing it: nothing in the database changes shape; a flow that stops using the package leaves
  only its connection's values.
