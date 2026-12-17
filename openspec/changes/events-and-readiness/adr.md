# ADR Review Manifest

- Status: completed
- Review date: 2026-12-17

## Review Summary

The choices of this change that are hard to undo once events and expiry exist are two new ADRs,
both **accepted** by the owner (17-Dec-2026, issue 37). The rest are in `design.md`.

## In-Force ADRs Reviewed

- [0013 Concurrency](../../../adr/0013-concurrency.md): events claimed with `FOR UPDATE SKIP LOCKED`; taken once and fired once with `ON CONFLICT DO NOTHING`
- [0014 Audit log and two roles](../../../adr/0014-audit-log-and-two-roles.md): the app's role gets `TRUNCATE` on day partitions only, never the audit months
- [0022 Bulk data rows audited per version](../../../adr/0022-bulk-data-rows-audited-per-version.md): a version's move to expired is its audit record
- [0023 Record blocks by day](../../../adr/0023-record-blocks-parquet-by-day.md): the inbox follows it; days are emptied whole
- [0024 Read and sealing locks](../../../adr/0024-read-and-sealing-locks.md): an event seal opens a read and seals under the sealing lock, never fetching under it
- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): the event seal is a seal task; a firing is a run
- [0030 Engine exceptions](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): inbox rows and periods are the engine's own work; retention scans days across tenants
- [0037 Task log lines](../../../adr/0037-task-log-lines-written-set-based.md): old lines deleted in bulk

None is superseded.

## New Durable ADRs Created

- [0038 The inbox](../../../adr/0038-the-inbox.md)
- [0039 Retention empties whole days](../../../adr/0039-retention-empties-whole-days.md)
