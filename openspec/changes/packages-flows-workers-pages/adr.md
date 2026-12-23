# ADR Review Manifest

- Status: no new ADR
- Review date: 2026-12-23

## Review Summary

No new ADR. The change puts pages in front of services that exist, in the way the Connections pages
and the run actions already work; its own choices, each with the alternative rejected, are in
`design.md`, and none is lasting beyond the ADRs in force.

## In-Force ADRs Reviewed

- [0003 Pages rendered on the server](../../../adr/0003-pages-rendered-on-the-server.md): every page and form is rendered on the server and works with scripts off
- [0007 A strict content policy](../../../adr/0007-strict-content-policy.md): no inline script or style; the refresh is a `meta` element, which the policy allows
- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): every query carries the request's tenant; the new index starts with it
- [0013 Concurrency](../../../adr/0013-concurrency.md): a form's change applies only at the row version its page read
- [0014 Audit log and two roles](../../../adr/0014-audit-log-and-two-roles.md): each action's audit record comes from the service, with the reason typed
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): two actions join the one rights table
- [0019 Catalog and operator settings](../../../adr/0019-catalog-and-operator-settings.md): the pages set and clear the operator's value; the code's stays under it
- [0045 Packages published into a registry](../../../adr/0045-packages-published-into-a-registry.md): installing and switching stay as decided there

None is superseded.
