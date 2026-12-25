# ADR Review Manifest

- Status: one new ADR, accepted (the owner, 25-Dec-2026)
- Review date: 2026-12-24

## Review Summary

One new ADR, [0050](../../../adr/0050-administration-on-the-dashboard.md): administration, which ADR 0032
kept on the server's machine, is done on the dashboard too. For the rest the pages stand in front of services that exist, in the way the pages of #173 do. The
masking of personal fields, the hourly write of a token's last use and the picture drawn on the
server are choices of this change, each with the alternative rejected in `design.md`; none goes
beyond the ADRs in force.

## In-Force ADRs Reviewed

- [0003 Pages rendered on the server](../../../adr/0003-pages-rendered-on-the-server.md): every page, form and the picture is rendered on the server and works with scripts off
- [0007 A strict content policy](../../../adr/0007-strict-content-policy.md): no inline script or style; the picture is coloured by the stylesheet's classes
- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): every query carries the request's tenant; each new index starts with it
- [0013 Concurrency](../../../adr/0013-concurrency.md): a form's change applies only at the row version its page read
- [0014 Audit log and two roles](../../../adr/0014-audit-log-and-two-roles.md): each action's audit record comes from the service; the audit page only reads
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): four actions join the one rights table
- [0019 Catalog and operator settings](../../../adr/0019-catalog-and-operator-settings.md): the pages set and clear the operator's value; the code's stays under it

- [0032 API tokens and the API](../../../adr/0032-api-tokens-and-the-api.md): amended by 0050; a token still never has the administrator's role
- [0049 Changes waiting for approval are kept as sent](../../../adr/0049-changes-waiting-for-approval-are-kept-as-sent.md): the pages show and decide what was kept, never what would be made anew
- [0039](../../../adr/0039-retention-empties-whole-days.md): versions whose records are no longer kept can't be compared, and the page says so

None is superseded.
