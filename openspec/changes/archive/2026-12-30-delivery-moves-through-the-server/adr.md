# ADR Review Manifest

- Status: completed
- Review date: 2026-12-30

## Review Summary

No new durable decision. Removing the commands follows the owner's decision on issue 209 (points 1
and 9, 29-Dec-2026) and the stance that developers stay off the servers (25-Dec-2026). No new
dependency, schema or pattern.

## In-Force ADRs Reviewed

- 0030 (the engine's own work, without an audit record): unchanged; every move left is audited.
- 0049 (changes waiting for approval): unchanged; sending a rejected record again still asks again.
