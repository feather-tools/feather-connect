# ADR Review Manifest

- Status: completed
- Review date: 2026-12-29

## Review Summary

No new ADR. The change adds tests and no dependency, and follows the decisions below as they stand. Where
a test shows the product doesn't keep one of them, the fix's own change decides (`design.md`, decision 5).

## In-Force ADRs Reviewed

- [0013 Concurrency](../../../adr/0013-concurrency.md): what must happen once is a unique constraint
- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): to be proven by the fault tests of Q-04, these
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): why servers' clocks may differ
- [0033 The delivery ledger](../../../adr/0033-the-delivery-ledger.md): a block recorded once, resumed at the first one not recorded
- [0035 The scheduler's leader row](../../../adr/0035-the-scheduler-leader-row.md): an old leader writes nothing
- [0038 The inbox](../../../adr/0038-the-inbox.md): an event taken once by its id
- [0053](../../../adr/0053-two-reads-ordered-by-tickets.md) and [0054](../../../adr/0054-reads-of-one-slice-side-by-side.md): the newest copy wins after a crash too

0061 is kept free for #207.

## New Durable ADRs Created

- None
