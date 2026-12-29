# 0061. One read is sorted into slices; a moved record's delivery waits for its old slice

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
  slice is unknown; a delivery of moved records waits behind its old slices' earlier deliveries.
- A read per slice that lists everything and keeps its own.
- One delivery line per route for the whole dataset.

## Decision Outcome

Chosen option: "the whole slice as home, and a wait behind the old slices". In short:

1. A read of several slices is one read task on the dataset's whole slice. That slice keeps the read's
   position and lock; each record goes to the slice `slice_of` says, where the read opens a version. A
   comparison is complete over the whole slice and every slice the dataset has. A complete read is refused as
   empty only when it kept nothing in all its slices together.
2. An event whose key can't say its slice (a split by a field, a day or a month) waits in the whole slice; its
   event seal fetches the record and sorts it.
3. A slice may have one open run seal task for polls and one for comparisons, besides its event seal: the rule
   of ADR 0054 point 4 now also takes whether the task is a comparison. Comparisons need a source that fetches
   by id, so tickets order what the two find.
4. A delivery of a version whose records moved from other slices waits behind every earlier delivery of the
   route in those slices that is not done for ordering, as it waits in its own slice. Both ways for one
   applying: a delivery in the old slice, a replay included, waits while such a delivery is applying; of two
   applying at once only the later waits. A delivery that waits for another slice is not skipped until that
   one is done. A replay or a resend of a set-aside record and a delivery of any other slice of the route wait for each other while one is
   applying, and while one waits for its turn later deliveries of other slices wait behind it. A delivery of a
   slice's state (a start, a catch-up, a superseding delivery) and one applying in another slice at an earlier
   commit wait for each other. A skipped or superseded delivery passes what it waited for in other slices to
   the later deliveries of its slice, back to the slice's last applied one. Where a record moved from is the seal's word, written into its block, not the read's.
   A delete noted in the whole slice for a record held in another slice moves the record there, so its
   version names that slice as moved from, and the same wait orders the delete after the record it deletes.

### Consequences

- Good, because the source is read once per poll or comparison, however many slices, and every trigger meets
  the same sorting function.
- Good, because an older version of a moved record can't land last: the two blocks are never in flight
  together.
- Bad, because a read that fails holds up every slice until its retry (accepted on #164, point 3).
- Bad, because while an old slice's line is stopped by a failure, a slice records moved into waits too.
- Rejected: a read per slice, which asks the source once per slice; one line per route, which would hold up
  every slice behind any one, always.
