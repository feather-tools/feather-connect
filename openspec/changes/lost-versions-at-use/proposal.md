## Why

A version keeps its records in stored blocks. After a database restore that left some of them
out, or a block removed by hand, the version still looks whole: nothing checks its blocks
outside the tests (issue 267; the same gap as issue 222). A delivery of such a version sends
fewer records than it holds and calls itself applied, and a page reads it as if nothing were
missing. R6.9 promises that a version whose stored data is gone is marked lost, never silently
skipped.

What people get: a version whose records are gone is marked lost the moment the hub would use
it, together with its deliveries. The mark says what happened and what to do, so an operator
never trusts a delivery that sent half a version.

## What Changes

- Before a delivery sends a version, and before a read of a slice's state uses one, the hub
  checks that the version's stored blocks are all there. The owner chose this place
  (31-Dec-2026, on issue 267: "Go with check at use. #267 builds option C: no scan, no new
  command, no ADR").
- A version found missing blocks is marked lost, with every delivery of it not applied yet. Each
  lost delivery gives its reason: the version's records are gone from the hub, as after a
  database restore, and they reach the route again only when they change at the source.
- The delivery fails as a lasting error, then ends lost; the read that found the gap fails
  naming the version and what to do.
- `docs/runbook.md` gets the entry "A version lost", and its restore section says the lost
  versions are found when they are used.

No scan, no new command, no ADR, no migration.

How we will know it is broken: each version marked lost logs a warning with the tenant, the
version and how many of its blocks were there, and writes the audit records of the version's
and each delivery's move to lost. No new measure or alert: the alert on a lost version comes
with the dashboard's alerts.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: a version whose stored records are gone is marked lost with its deliveries.

## Impact

- Code: `fcon_server.data.versions` (the check, the mark and its reason),
  `fcon_server.data.snapshot` (a version found missing blocks is marked lost),
  `fcon_server.delivery.order` (a delivery of a version's changes checks it before it
  starts), `fcon_server.worker.deliveries` (the mark kept after the delivery's transaction rolls
  back), `fcon_server.delivery.operating` (lost deliveries carry the reason), `fcon_server.data.lookups`
  and the `fcon data record --as-of` command (the same).
- Docs: `docs/runbook.md`, `docs/requirements.md` § 7 (R6.9).
