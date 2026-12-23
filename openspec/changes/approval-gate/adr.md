# ADR Review Manifest

- Status: one new ADR, accepted by the owner on 23-Dec-2026
- Review date: 2026-12-23

## Review Summary

[0048 Changes waiting for approval are kept as sent](../../../adr/0048-changes-waiting-for-approval-are-kept-as-sent.md)
is new: it changes issue #31 point 9 and adds an exception to convention 14, both agreed by the owner.

## In-Force ADRs Reviewed

- [0009 Tenants on every row](../../../adr/0009-tenants-on-every-row.md): kept changes carry the tenant
- [0013 Concurrency](../../../adr/0013-concurrency.md): a decision applies at the hold's row version
- [0016 Users, roles and one rights check](../../../adr/0016-users-roles-and-one-rights-check.md): the approver grant and the personal-data right decide who sees and decides
- [0019 The catalog and operator settings](../../../adr/0019-catalog-and-operator-settings.md): rules and limits are settings, the operator's over the code's
- [0022 Bulk data rows audited per version](../../../adr/0022-bulk-data-rows-audited-per-version.md): the pattern the kept blocks follow
- [0025 Shared core in the flow library](../../../adr/0025-shared-core-in-the-flow-library.md): the rules live there, for both engines
- [0031 PyArrow in the flow library](../../../adr/0031-pyarrow-in-the-flow-library.md): the `shape` frame's pieces cross as Arrow
- [0033 The delivery ledger](../../../adr/0033-the-delivery-ledger.md): order per slice and each block done once are unchanged
- [0042 The change table](../../../adr/0042-the-change-table.md): the Postgres connector's writes and reverse are unchanged

None is superseded.
