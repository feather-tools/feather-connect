# ADR Review Manifest

- Status: completed
- Review date: 2026-12-29

## Review Summary

No new durable decision. Locking the flow's row before deciding a start is the pattern Run now and
readiness already follow under ADR 0013 (concurrency: rows locked, short transactions); this change
makes the scheduler and the day's run go through the same function. No new dependency, schema or
pattern.

## In-Force ADRs Reviewed

- 0013 (concurrency): followed; the flow's row is locked before the runs going, as the other starts
  already did.
- 0030 (the engine's own work, without an audit record): unchanged; a run by hand keeps its audit
  record.
- 0061 (several triggers): comparison runs stay counted apart from polls.
