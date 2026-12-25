# ADR Review Manifest

- Status: proposed, waiting for the owner on the PR
- Review date: 2026-12-25

## Review Summary

One new ADR, 0051, for writing resealed rows without a new version or an audit record each. The
rest is in `design.md`.

## In-Force ADRs Reviewed

- [0022 Bulk data rows audited per version](../../../adr/0022-bulk-data-rows-audited-per-version.md): the precedent of one record for many rows
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): the one way across tenants, which gets one more named statement
- [0036 Connection secrets sealed with Fernet](../../../adr/0036-connection-secrets-sealed-with-fernet.md): the current and the previous key; this change is the command it announces
- [0044 OAuth2 tokens shared and fetched by the worker](../../../adr/0044-oauth2-tokens-shared-and-fetched-by-the-worker.md): the tokens sealed, and the token bound to its secrets' versions

## New Durable ADRs Created

- [0051 Secrets sealed again without a new version](../../../adr/0051-secrets-sealed-again-without-a-new-version.md)
