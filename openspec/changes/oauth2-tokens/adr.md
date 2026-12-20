# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-20

## Review Summary

One new ADR, 0044, for where OAuth2 tokens are fetched and kept; it waits for the owner's
acceptance with the proposal and specs. The rest is in `design.md`. 0043 is taken by #58's
webhook ADR, not yet on main; this change is rebased on #58 before it is built.

## In-Force ADRs Reviewed

- [0036 Connection secrets sealed with Fernet](../../../adr/0036-connection-secrets-sealed-with-fernet.md): access and rotated refresh tokens are sealed the same way, at a place that names their side and purpose
- [0041 Connector packages](../../../adr/0041-connector-packages.md): the sign-in is declared on the package, whose connection has a read side and a write side; each side signs in on its own
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): lease moves and the call budget are engine moves, unaudited; new tokens and failures are audited
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): the refresh lease, expiries and the budget compare `statement_timestamp()`
- 0043 Webhooks verified with their connection's secret (on #58's branch): the precedent of secrets that stay in the worker

## New Durable ADRs Created

- [0044 OAuth2 tokens are fetched by the worker and shared in one table per side](../../../adr/0044-oauth2-tokens-shared-and-fetched-by-the-worker.md)
