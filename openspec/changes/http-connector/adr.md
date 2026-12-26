# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-26

## Review Summary

One new ADR, 0057, for the operator's choice of sign-in. 0053 to 0055 are #206's.

## In-Force ADRs Reviewed

- [0025 Shared core in the flow library](../../../adr/0025-shared-core-in-the-flow-library.md): what another connector needs too goes in the library
- [0036 Connection secrets sealed with Fernet](../../../adr/0036-connection-secrets-sealed-with-fernet.md): keys and passwords are kept as any secret
- [0041 Connector packages](../../../adr/0041-connector-packages.md): one more package, its sides set apart
- [0044 OAuth2 tokens shared and fetched by the worker](../../../adr/0044-oauth2-tokens-shared-and-fetched-by-the-worker.md): unchanged; OAuth2 is now one of the kinds a package may offer
- [0046 Hosts run as pool users](../../../adr/0046-hosts-run-as-pool-users.md): the host handed a key is isolated as today

## New Durable ADRs Created

- [0057 The operator chooses a connection's sign-in](../../../adr/0057-operators-choose-the-sign-in.md)
