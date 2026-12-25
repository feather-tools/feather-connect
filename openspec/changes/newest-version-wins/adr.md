# ADR Review Manifest

- Status: completed; the two new ADRs wait for the owner
- Review date: 2026-12-25

## Review Summary

Two choices of this change bind every later one on issue 164, and both are hard to undo: how two reads
are ordered, and which reads of a slice may run side by side. Each is an ADR, **proposed** until the
owner accepts it. The rest is in `design.md`.

## In-Force ADRs Reviewed

- 0024 (read and sealing locks): superseded by 0052 once that is accepted. Its sealing lock and its
  commit numbers are kept, and restated there.
- 0013 (concurrency), 0020 and 0022 (sealed versions, bulk rows): kept; record state gains two columns.
- 0029 (the database's clock for expiries): kept; tickets are not an expiry.
- 0030 (engine exceptions): kept; asking again is the engine's own work, with no audit record.
- 0038 (the inbox): kept; a record to ask for again waits there as a trigger event.

## New Durable ADRs Created

- [0051](../../../adr/0051-two-reads-ordered-by-tickets.md): two reads ordered by tickets from one
  database sequence. Proposed.
- [0052](../../../adr/0052-reads-of-one-slice-side-by-side.md): reads of one slice side by side, one of
  each way. Proposed; supersedes 0024.
