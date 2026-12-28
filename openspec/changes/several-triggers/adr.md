# ADR Review Manifest

- Status: proposed
- Review date: 2026-12-28

## Review Summary

One new ADR, 0061: a read of several slices goes through the dataset's whole slice, an event whose key can't
say its slice waits there, a slice keeps one open run seal for polls and one for comparisons, and a moved
record's delivery waits for its old slice. Declaring the triggers, the comparison's schedule as a setting, and
sync by id on such a dataset need none: they follow decisions already in force.

## In-Force ADRs Reviewed

- [0038 The inbox](../../../adr/0038-the-inbox.md): webhooks to a polled dataset are stored as any event
- [0053 Two reads ordered by tickets](../../../adr/0053-two-reads-ordered-by-tickets.md): polls, fetches and comparisons of one dataset are ordered by tickets
- [0054 Reads of one slice side by side](../../../adr/0054-reads-of-one-slice-side-by-side.md): point 4 refined by 0061
- [0055 Only the source's answer deletes](../../../adr/0055-only-the-sources-answer-deletes.md): a comparison read once still asks the source before a delete
- [0056 What runs first in a flow](../../../adr/0056-what-runs-first-in-a-flow.md): comparison runs carry the trigger `comparison`
- [0060 Sync by id through the inbox](../../../adr/0060-sync-by-id-through-the-inbox-force-push-a-delivery.md): a sync of a polled dataset takes the same path

## New Durable ADRs Created

- [0061 One read is sorted into slices; a moved record's delivery waits for its old slice](../../../adr/0061-one-read-sorted-into-slices-a-moved-record-waits-for-its-old-slice.md)
