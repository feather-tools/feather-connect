# 0061. One read of a key-hash split is sorted into its buckets; value, day and month splits wait for #250

- Status: accepted (the owner, 29-Dec-2026)
- Refines: ADR-0054, point 4 (one open seal task of each kind per slice)
- Date: 2026-12-28, refined 2026-12-29
- Decision-makers: the project owner
- Decided in: issue #164, design points 3 and 5, and the points agreed on issue #207 (28-Dec-2026); built in
  issue #207; splits by a value, a day or a month moved to issue #250 (the owner, 29-Dec-2026)

## Context and Problem Statement

One dataset is now polled, pushed and compared in full at once, and a polled dataset split by its key's hash
is read once, each record sorted into its bucket. Until now a read task and its seal belonged to one slice, a
pushed dataset's comparison read its source once per bucket, and a slice had one open run seal task. Two
questions follow: where a read of several slices keeps its position and lock, and how a slice's polls and
comparisons share it. A third, how a record that moves between slices is kept from landing older-last at a
destination, arises only for splits by a value, a day or a month.

## Considered Options

- The dataset's whole slice (its values empty) as the home of a read of several buckets.
- A read per slice that lists everything and keeps its own.
- For splits whose records can move: one slice applying at a time per route, or waits behind the slices a
  version's records moved from (both built here first, both left with the splits for #250).

## Decision Outcome

Chosen option: "the whole slice as home, for a key-hash split; other splits left for #250". In short:

1. A read of a key-hash split is one read task on the dataset's whole slice. That slice keeps the read's
   position and lock; each record goes to the bucket `slice_of` says, where the read opens a version. A
   comparison is complete over the whole slice and every slice the dataset has. A complete read is refused as
   empty only when it kept nothing in all its slices together.
2. A key decides its bucket, so an event, a sync by id and a question asked again wait in their key's bucket,
   as before.
3. A slice may have one open run seal task for polls and one for comparisons, besides its event seal: the rule
   of ADR 0054 point 4 now also takes whether the task is a comparison. Comparisons need a source that fetches
   by id, so tickets order what the two find.
4. Webhooks and a comparison on a dataset split by a value, a day or a month are refused when the dataset is
   made, and a poll of one still fails its plan for good, "not built yet". A record never changes slice on a
   dataset this change reads, so each route's slices keep their own delivery lines, side by side. Refined on
   29-Dec-2026 (the owner): the first build read such splits once and made a route whose records can move
   apply one slice at a time; ten review rounds kept finding orderings across slices it did not close (a write
   still in flight past an expired lease, whole-slice replacement, a failed task with an unrecorded write).
   Those splits, and the ordering of a record that moves between slices, are designed in #250.

### Consequences

- Good, because the source is read once per poll or comparison, however many buckets, and every trigger meets
  the same sorting function.
- Good, because no record moves between slices, so the destination's check within a slice keeps the newest.
- Bad, because a read that fails holds up every bucket until its retry (accepted on #164, point 3).
- Bad, because a polled dataset split by a value, a day or a month gets no webhooks, comparison or sync by id
  until #250.
- Rejected: a read per slice, which asks the source once per slice.
