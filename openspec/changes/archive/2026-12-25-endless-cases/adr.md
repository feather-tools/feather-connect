# ADR Review Manifest

- Status: no new ADR
- Review date: 2026-12-25

## Review Summary

No new ADR: the change applies convention 19 to two existing paths. Its choices, each with the
alternatives rejected, are in `design.md`.

## In-Force ADRs Reviewed

- [0028 Our own engine on Postgres](../../../adr/0028-our-own-engine-on-postgres.md): tries, waits and claims stay as they are
- [0030 Engine exceptions to tenant scope and audit](../../../adr/0030-engine-exceptions-to-tenant-scope-and-audit.md): the tasks a switch moves or cancels go through the store's helpers, audited
- [0034 A route starts from the snapshot](../../../adr/0034-route-starts-from-the-snapshot.md): why a skipped delivery loses nothing when its route comes back
- [0045 Packages published into a registry](../../../adr/0045-packages-published-into-a-registry.md): a switch taking effect, whose dropped flows this settles

None is superseded.
