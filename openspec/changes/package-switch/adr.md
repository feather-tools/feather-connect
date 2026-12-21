# ADR Review Manifest

- Status: no new ADR
- Review date: 2026-12-20

## Review Summary

No new ADR: ADR 0044 records #64's whole design, switching included (its point 4: one
switched-on version per package on one state row, a switch taking effect once a host of the new
version has started on a worker, the old version serving until then, going back only to a
version that served). This change's own choices, each with the alternative rejected, are in
`design.md`; none is lasting beyond what ADR 0044 already says.

## In-Force ADRs Reviewed

- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): the state row carries the tenant; a worker hosts only its tenant's registry versions, and its claim takes hosted tasks only of its tenant
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): switching, cancelling and restarting are actions in the one rights check, an operator or above; listing a viewer
- [0029 The database's clock for expiries](../../../adr/0029-database-clock-for-expiries.md): a switch's start time
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): a worker's writes on the state row go through the store's helpers, audited as `system:worker`
- [0019 The catalog and operator settings](../../../adr/0019-catalog-and-operator-settings.md): the catalog's entries move to the switched-on version; an operator's values stay on the entries, so a flow's switch carries across
- [0032 API tokens and the API](../../../adr/0032-api-tokens-and-the-api.md): the commands go through the API; a publishing token may not switch
- [0034 A route starts from the snapshot](../../../adr/0034-route-starts-from-the-snapshot.md): a route new to its dataset at a switch starts there
- [0044 Packages published into a registry](../../../adr/0044-packages-published-into-a-registry.md): this change builds its point 4

None is superseded.
