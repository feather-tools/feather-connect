# ADR Review Manifest

- Status: completed
- Review date: 2026-12-18

## Review Summary

ADR review completed for this change. No major durable architectural decision was introduced:
both design decisions apply ADR 0016's single rights check to the menu.

## In-Force ADRs Reviewed

All 37 repository-level ADRs, 0001 to 0037, are accepted and none is superseded. Those bearing
on this change:

- 0003 Pages rendered on the server: the menu is worked out in Python; the template only prints it.
- 0007 Strict content policy: greyed items take their look from the stylesheet, never `style=""`.
- 0016 Users, roles and one rights check: the menu asks the same rights table the server refuses with.
- 0032 API tokens and the API: tokens carry the approver grant too; the menu is for dashboard users only.

## New Durable ADRs Created

- None. No new repository-level ADR file was created.
