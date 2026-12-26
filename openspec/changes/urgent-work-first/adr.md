# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-25

## Review Summary

One new ADR, 0056, for the order of a flow's waiting work. The Postgres fetch needs none.

## In-Force ADRs Reviewed

- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): the claim, which 0056 adds an order to
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): a turn's minute is on that clock
- [0030 The engine's exceptions](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): still one claim across tenants, unaudited
- [0038 The inbox](../../../adr/0038-the-inbox.md): an event seal is what a webhook starts
- [0048 Budget windows counted without audit](../../../adr/0048-budget-windows-counted-without-audit.md): one more count in the same rows

## New Durable ADRs Created

- [0056 What runs first in a flow](../../../adr/0056-what-runs-first-in-a-flow.md)
