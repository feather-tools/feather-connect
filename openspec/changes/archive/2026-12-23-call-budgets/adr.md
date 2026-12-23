# ADR Review Manifest

- Status: accepted (the owner, 23-Dec-2026)
- Review date: 2026-12-21

## Review Summary

One new ADR, 0048, for counting budget windows without an audit record. It is numbered 0048
because main has 0045 to 0047: the packaging design (0045) and hosts run as pool users (0046),
from issues 65 to 68, and the SAP connector's pass-through iFlow (0047), from issue 124. The rest
is in `design.md`.

## In-Force ADRs Reviewed

- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): budgets live in Postgres beside the engine; a budget wait is a task wait
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): windows and block ends are counted by `statement_timestamp()`
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): parking and waking are engine moves, unaudited
- [0037 Task log lines written set-based](../../../adr/0037-task-log-lines-written-set-based.md): the precedent of a table written without an audit record

## New Durable ADRs Created

- [0048 Budget windows counted without an audit record](../../../adr/0048-budget-windows-counted-without-audit.md)
