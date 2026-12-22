# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-22

## Review Summary

One new ADR, 0047, for reaching SAP S/4HANA through one CPI pass-through iFlow with SAP's data
model kept in the connector; it waits for the owner's acceptance with the proposal and specs. The
issue's "Touches" line claimed 0040, which the simulator's ADR has since taken. The rest is in
`design.md`.

## In-Force ADRs Reviewed

- [0041 Connector packages](../../../adr/0041-connector-packages.md): the package is a distribution found by the `fcon.connectors` entry point; its connection has a read side and a write side
- [0044 OAuth2 tokens fetched by the worker](../../../adr/0044-oauth2-tokens-shared-and-fetched-by-the-worker.md): each side signs in with client credentials through the worker; the package's code holds only the access token
- [0043 Webhooks verified on the server](../../../adr/0043-webhooks-verified-on-the-server.md): a price push is verified by the hub's receiver before the connector reads the price
- [0040 The simulator apart from the product](../../../adr/0040-the-simulator-apart-from-the-product.md): ERP 1 grows in the simulator's own package; the product never imports it
- [0008 fcon technical names](../../../adr/0008-fcon-technical-names.md): the package is `fcon-connector-sap-s4-cpi`, the iFlow `fcon`, the CPI roles `fcon.read` and `fcon.write`

## New Durable ADRs Created

- [0047 SAP S/4HANA is reached through one CPI pass-through iFlow, its data model kept in the connector](../../../adr/0047-sap-through-one-cpi-pass-through-iflow.md)
