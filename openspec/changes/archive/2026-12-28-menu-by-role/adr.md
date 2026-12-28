# ADR Review Manifest

- Status: completed
- Review date: 2026-12-27

## Review Summary

ADR review completed for this change, again after main's ADRs up to 0057 were merged. No major
durable architectural decision was introduced: the design decisions apply ADR 0016's single rights
check to the menu.

## In-Force ADRs Reviewed

All repository-level ADRs, 0001 to 0057. Those bearing on this change:

- 0003 Pages rendered on the server: the menu is worked out in Python; the template only prints it.
- 0016 Users, roles and one rights check: the menu asks the same rights table the server refuses with.
- 0050 Administration on the dashboard: its four pages keep their addresses and tabs; each gets an item.
- 0052 Three roles, no developer: the menu knows a viewer, an operator and an administrator.

## New Durable ADRs Created

- None. No new repository-level ADR file was created.
