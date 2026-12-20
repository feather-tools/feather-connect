# ADR Review Manifest

- Status: new ADR
- Review date: 2026-12-20

## Review Summary

One new ADR, [0044](../../../adr/0044-hosts-run-as-pool-users.md): the worker's container runs
as root with three rights and starts each package host as a user of a fixed pool. It amends ADR
0015, whose image runs only as an ordinary user, as ADR 0043 said it would ("ADR 0015's amendment
for the worker's user switching comes with #66"). ADR 0015 is not edited. This change's other
choices, each with the alternative rejected, are in `design.md`.

## In-Force ADRs Reviewed

- [0015 One image, Compose with Caddy and an outside Postgres](../../../adr/0015-container-setup.md): amended by 0044 for the worker's container (root with three rights, an init); the server and the upgrade still run as the ordinary user
- [0006 Settings from environment variables](../../../adr/0006-settings-from-environment-variables.md): `FCON_HOST_USERS`, `FCON_HOSTS_UNISOLATED` and the limits are environment variables
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): the banner is an action of the one rights check, an operator or above
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): the worker's row keeps its heartbeat unaudited; its insert, audited, carries the reason when unisolated
- [0043 Packages published into a registry](../../../adr/0043-packages-published-into-a-registry.md): this change builds its point 8

None is superseded.
