## Why

One dataset will soon be polled, pushed to, compared in full and synced by hand (issue 164). Two things
are missing for that. A Postgres source can't be asked for one record by its key, so nothing but a poll or
a full read can bring a change. And a flow's work runs oldest first, so a webhook's order can wait behind
an hour of comparison. This change (issue 205, part 1 of 4) adds both.

## What Changes

- **Postgres: fetch by key.** The connector's table and query streams give the current rows of the keys
  asked for, and say which keys have no row. A pushed dataset whose events only name a record can so be
  read from Postgres.
- **The connector kit** gets a check for any source's fetch, which the Postgres connector's tests use.
- **What runs first in a flow:** a manual sync or force push, then webhooks and other events, then the
  scheduled poll, then the full comparison. Nothing running is stopped. Manual sync and force push come
  with issue 208; their place in the order is ready.
- **Room kept for urgent work:** one of a flow's places and one of a worker's tasks at once, and a tenth
  of the calls of a budget whose source can fetch by key.
- **A turn for the rest:** a waiting poll or comparison goes ahead once a minute, and a tenth of the calls
  is kept from urgent work too.
- ADR 0056: how the order works.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `postgres-connector`: a row is read again by its key.
- `running-work`: urgent work goes ahead of scheduled work.
- `call-budgets`: a share of a budget's calls is kept for urgent work.

## How we will know it is broken

- **Logs:** nothing new. A task's wait for a budget already logs the budget and the time.
- **Seen by the operator:** the run's page shows what waits. The runbook gets an entry, "A webhook's
  change is late", with a query of what waits in a flow by trigger.
- **Alerts:** none.

## Impact

- Code: `fcon_connector_postgres` (reading), `fcon_sdk.testing` (the kit's check), `fcon_server.engine` and
  `fcon_server.store` (the claim), `fcon_server.budgets`, the worker's supervisor, the deliver task.
- Database: one migration that only adds: two columns and an index on the task, a column on the budget window.
- Docs: `adr/0056`, `docs/architecture.md`, `docs/runbook.md`, the connector's README, `docs/requirements.md` § 7.
- Not in this change: an event still waits while a comparison reads *its own* slice; issue 206 lets the two
  run side by side.
