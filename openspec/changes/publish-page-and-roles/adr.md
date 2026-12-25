# ADR Review Manifest

- Status: one new ADR, accepted (the owner agreed the design on #190, 25-Dec-2026)
- Review date: 2026-12-25

## Review Summary

One new ADR, [0051](../../../adr/0051-three-roles-no-developer.md): the developer role is retired. The
upload is a page in front of a service that exists; its choices are in `design.md`.

## In-Force ADRs Reviewed

- [0007 A strict content policy](../../../adr/0007-strict-content-policy.md): the form has no script and no inline style
- [0010 Database upgrades](../../../adr/0010-database-upgrades.md): the migration updates rows only; the constraints narrow in a later release
- [0014 Audit log and two roles](../../../adr/0014-audit-log-and-two-roles.md): the migration writes an audit record for each row it changes
- [0015 One container image](../../../adr/0015-container-setup.md): the server's disk stays read-only; a volume holds uploads while they arrive
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): amended by 0051
- [0032 API tokens and the API](../../../adr/0032-api-tokens-and-the-api.md): amended by 0051
- [0045 Packages published into a registry](../../../adr/0045-packages-published-into-a-registry.md): the page uses the same service, never runs package code, and keeps no file's contents in the audit log
