## Why

When a destination lost a record, or someone fixed a record in the source and wants it out now, an operator
today waits for the next event or comparison, or asks a developer. Issue 164 agreed a manual sync by id and a
force push; issue 208, the third of its four parts, builds them. Records then reach the routes in seconds,
from the dashboard, the command line or the API, and an older copy still never wins.

## What Changes

- **Sync by id.** An operator gives up to 100 record ids of a dataset. The hub asks the source for each one,
  stores what changed and sends it, ahead of scheduled work. Each id gets one of three answers: changed and
  sent (to which routes), no change, or not found. A record that is not found, but that the hub held, is
  deleted now, as the source said.
- **Force push.** With a reason, the operator sends records that haven't changed again, to the routes they
  leave ticked. Each route's approval rules still apply. A paused route stays paused: what was synced waits
  there.
- **Where it is:** a "Sync by ID" tab on the dataset's page, with the dataset's recent syncs and a page of
  answers for each; `fcon datasets refresh <dataset> <id...>`, with `--force`; and the API.
- **The slice of a record fetched by id** comes from one function, by the key's hash or a field's value,
  which issue 207 reuses for its single read.
- **For now, datasets that take events and fetch by key.** A polled dataset gets it with issue 207, which
  lets one dataset have several triggers (scope sent to the owner).
- ADR 0060: a sync goes through the inbox; a force push is a delivery of its own.

## Capabilities

### New Capabilities

- `record-sync`: sync records by id, and force push them, from the dashboard, the command line and the API.

### Modified Capabilities

None.

## How we will know it is broken

- **Logs:** one line per sync, with the request id: the dataset, how many ids, whether it is a force push.
  Never an id or a record. The answers come from the existing event seal and delivery logs.
- **Seen by the operator:** the answers page shows each id that still waits, and why, for example the flow
  is off, or the route is paused. The runbook gets an entry, "A sync by id waits".
- **Alerts:** none.

## Impact

- Code: `fcon_server.events` (manual events, each event's answer), the event seal, `fcon_server.delivery` (the
  forced delivery), a new `fcon_server.syncing`, the dataset's pages, the API, `fcon_cli` (a `datasets`
  command), the rights, `fcon_sdk.core.partitions`.
- Database: one migration that only adds: two tables, three columns, and one more delivery kind.
- Docs: `adr/0060`, `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7.
- Not in this change: a polled dataset (#207), a full comparison now and the SAP feed (#227).
