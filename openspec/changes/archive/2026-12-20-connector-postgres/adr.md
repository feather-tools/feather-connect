# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-20

## Review Summary

One new ADR, 0042, for the change table a database connector keeps in the operator's database;
it waits for the owner's acceptance with the proposal and specs. The rest is in `design.md`.

## In-Force ADRs Reviewed

- [0041 Connector packages](../../../adr/0041-connector-packages.md): the package is a distribution found by the `fcon.connectors` entry point, its connection has a read side and a write side; general streams and operations extend the kit without changing that decision
- [0008 fcon technical names](../../../adr/0008-fcon-technical-names.md): the package is `fcon-connector-postgres`; the change table `fcon_change`
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): nothing new in the product's database, so no new exception

## New Durable ADRs Created

- [0042 The change table](../../../adr/0042-the-change-table.md): a database connector keeps a record of its changes, and the rows as they were, in the operator's database, created by the operator, kept 30 days
