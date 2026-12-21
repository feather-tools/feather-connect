# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-21

## Review Summary

One new ADR, 0047, for counting budget windows without an audit record. It is numbered 0047
because main has 0044 and the packaging branch (issues 65 to 68, not yet merged) brings two
more; whichever merges second renumbers. The rest is in `design.md`.

## In-Force ADRs Reviewed

- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): budgets live in Postgres beside the engine; a budget wait is a task wait
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): windows and block ends are counted by `statement_timestamp()`
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): parking and waking are engine moves, unaudited
- [0037 Task log lines written set-based](../../../adr/0037-task-log-lines-written-set-based.md): the precedent of a table written without an audit record

## New Durable ADRs Created

- [0047 Budget windows counted without an audit record](../../../adr/0047-budget-windows-counted-without-audit.md)
