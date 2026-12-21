# ADR Review Manifest

- Status: no new ADR
- Review date: 2026-12-20

## Review Summary

No new ADR: ADR 0044 records #64's whole design, installing, withdrawing and uninstalling
included (its points 3 and 7). This change's own choices, each with the alternative rejected,
are in `design.md`; none is lasting beyond what ADR 0044 already says.

## In-Force ADRs Reviewed

- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): every install request and version carries the tenant; the worker's cache holds folders fixed by a file's checksum, the same in every tenant
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): installing, withdrawing and uninstalling are actions in the one rights check, an operator or above
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): an install request's lease
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): the worker's claim, the sweeper's scan of answered installs and the cache's check read across tenants and write in each row's tenant
- [0032 API tokens and the API](../../../adr/0032-api-tokens-and-the-api.md): the commands go through the API; a publishing token may not install
- [0044 Packages published into a registry](../../../adr/0044-packages-published-into-a-registry.md): this change builds its points 3 and 7

None is superseded.
