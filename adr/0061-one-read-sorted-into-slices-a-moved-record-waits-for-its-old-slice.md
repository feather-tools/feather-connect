# 0061. One read is sorted into slices; a route whose records can move applies one slice at a time

- Status: proposed
- Refines: ADR-0054, point 4 (one open seal task of each kind per slice)
- Date: 2026-12-28
- Decision-makers: the project owner
- Decided in: issue #164, design points 3 and 5, and the points agreed on issue #207 (28-Dec-2026); built in
  issue #207

## Context and Problem Statement

One dataset is now polled, pushed and compared in full at once, and a polled dataset split by a field, a day,
a month or its key's hash is read once, each record sorted into its slice. Until now a read task and its seal
belonged to one slice, a pushed dataset's comparison read its source once per bucket, and a slice had one open
run seal task. Three questions follow: where a read of several slices keeps its position and lock, where an
event waits when its key alone can't say its slice, and how a record that moves to another slice is kept from
landing older-last at a destination, now that its two slices are delivered side by side.

## Considered Options

- The dataset's whole slice (its values empty) as the home of a read of several slices and of events whose
  slice is unknown; on a route whose records can move, one slice applying at a time.
- A read per slice that lists everything and keeps its own.
- Waits behind the slices a version's records moved from (built first, replaced on 29-Dec-2026).
- One delivery line per route for the whole dataset.

## Decision Outcome

Chosen option: "the whole slice as home, and one slice applying at a time". In short:

1. A read of several slices is one read task on the dataset's whole slice. That slice keeps the read's
   position and lock; each record goes to the slice `slice_of` says, where the read opens a version. A
   comparison is complete over the whole slice and every slice the dataset has. A complete read is refused as
   empty only when it kept nothing in all its slices together.
2. An event whose key can't say its slice (a split by a field, a day or a month) waits in the whole slice; its
   event seal fetches the record and sorts it.
3. A slice may have one open run seal task for polls and one for comparisons, besides its event seal: the rule
   of ADR 0054 point 4 now also takes whether the task is a comparison. Comparisons need a source that fetches
   by id, so tickets order what the two find.
4. On a route of a dataset whose split can move a record (by a value, a day or a month), deliveries apply in
   one slice at a time: a delivery does not start while one of another slice is applying or reversing; within
   a slice the commit order stays. The next to start is the earliest by commit that could start in its own
   slice, so a busy slice can't keep another waiting; one sending never waits for one waiting, so no two wait
   for each other. With no older copy in flight beside a newer one, the destination's check, which leaves out
   an older copy once a newer one is recorded, covers whatever made it. A route of a dataset split by key hash,
   or not split, keeps its slices side by side. A reverse sends too: on such a route only the route's last
   applied delivery is reversed, none while another is sending. Where a record moved from is the seal's word, written into its
   block, not the read's: snapshots and a delete's last content follow it. A delete noted in the whole slice
   for a record held in another slice moves the record there. Refined on 29-Dec-2026 (the owner): the first
   build made a delivery wait behind the slices its version's records moved from, and five review rounds kept
   finding older copies that named no move (replays, resends, restarts, supersedes, skips, chains of moves, a
   supersede committed while a start read its waits), each one more special case.

### Consequences

- Good, because the source is read once per poll or comparison, however many slices, and every trigger meets
  the same sorting function.
- Good, because an older copy of a record can't land last, whatever made it: two slices' blocks are never in
  flight together, and one rule replaces the special cases.
- Bad, because a read that fails holds up every slice until its retry (accepted on #164, point 3).
- Bad, because a route whose records can move no longer sends its slices side by side, so it delivers slower.
- Rejected: a read per slice, which asks the source once per slice; one line per route, which would hold up
  every slice behind a failure in any one (here a failure stops its own slice only); waits behind the slices
  records moved from, which needed a special case for every older copy that named no move.
