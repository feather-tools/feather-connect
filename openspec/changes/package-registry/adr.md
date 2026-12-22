# ADR Review Manifest

- Status: accepted (the owner, 22-Dec-2026)
- Review date: 2026-12-19

## Review Summary

One new ADR, 0045, records the whole packaging design of #64 (catalogue decision D-06), since
this change is its first build and the later builds (#66 to #69) rest on it. It waits for the
owner's acceptance. This change's own choices are in `design.md`.

## In-Force ADRs Reviewed

- [0004 Postgres 18 only](../../../adr/0004-postgres-18-only.md): the registry is kept in it; no second store
- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): every registry row carries the tenant; nothing is shared across tenants
- [0015 Container setup](../../../adr/0015-container-setup.md): no image registry or container runtime is added; its amendment for user switching comes with #66
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): publishing is an action in the one rights check, an operator or above
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): the sweeper's scan reads across tenants and writes in each row's tenant
- [0032 API tokens and the API](../../../adr/0032-api-tokens-and-the-api.md): the token gets a scope; a publish-only token acts only on the publish route
- [0036 Connection secrets sealed with Fernet](../../../adr/0036-connection-secrets-sealed-with-fernet.md): an index's password is sealed the same way
- [0041 Connector packages](../../../adr/0041-connector-packages.md): connector packages reach a worker as pinned libraries of a flow package's lock

None is superseded.
