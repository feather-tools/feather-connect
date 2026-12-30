# ADR Review Manifest

- Status: completed
- Review date: 2026-12-30

## Review Summary

One new decision: ADR 0064, commands that change the product's data go through the server, with
its exceptions and the commands still to move (the owner, 30-Dec-2026). AGENTS.md gains convention
22, which names it.

## In-Force ADRs Reviewed

- 0030 (the engine's own work, without an audit record): unchanged; the moves added are audited.
- 0049 (changes waiting for approval): unchanged; a worker judges what waits, as before.
- 0056 (urgent deliveries lend their urgency): unchanged.
