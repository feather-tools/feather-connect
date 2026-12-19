# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-18

## Review Summary

One new ADR, 0041, for the choices that are hard to undo once connector packages exist; it
waits for the owner's acceptance with the proposal and specs. The rest is in `design.md`.

## In-Force ADRs Reviewed

- [0002 Three packages](../../../adr/0002-three-packages.md): the three product packages stay; connector and template packages are workspace members beside them, under `packages/connectors/` and `packages/templates/` (#118 point 11)
- [0008 fcon technical names](../../../adr/0008-fcon-technical-names.md): packages named `fcon-connector-<system>` and `fcon-template-<name>`; the entry point group `fcon.connectors`
- [0019 Catalog and operator settings](../../../adr/0019-catalog-and-operator-settings.md): the catalog records each binding's package, version, stream or operation and side; a recorded version never changes
- [0025 Shared core in the flow library](../../../adr/0025-shared-core-in-the-flow-library.md) and [0026 Test kit in the flow library](../../../adr/0026-test-kit-in-the-flow-library.md): the kit lives in `fcon_sdk`; a connector package depends on it only
- [0036 Connection secrets sealed with Fernet](../../../adr/0036-connection-secrets-sealed-with-fernet.md): a side's secret is sealed under its side's name, so a value copied to the other side does not open

None is superseded.

## New Durable ADRs Created

- [0041 Connector packages](../../../adr/0041-connector-packages.md)
