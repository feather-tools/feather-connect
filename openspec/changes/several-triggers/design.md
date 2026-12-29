## Context

Issue 164's design was agreed point by point on 25-Dec-2026 and split into four parts; this change is the
last, issue 207, with the points agreed for it on 28-Dec-2026. The three before it built what it stands on:
urgent work first and tasks that carry their trigger (#205, ADR 0056); tickets that order two reads, reads of
one slice side by side by way, and deletes only on the source's word (#206, ADRs 0053 to 0055); sync by id
through the inbox and `slice_of`, the one function that sorts a record into its slice (#208, ADR 0060).

Today the plan of a polled dataset split by a day, a month or a value fails for good ("not built yet"), and
a pushed dataset's comparison reads its source once per bucket of its key's hash, keeping each time only that
bucket's records. A read already sorts each record it gets into the slice its values say, opening a version
there; what is missing is a plan that reads once, a trigger list on the dataset, and a schedule of its own for
the comparison.

```mermaid
flowchart LR
  poll["Poll: flow's schedule"] -->|"read task, way read"| whole
  cmp["Full comparison: dataset's schedule"] -->|"read task, way comparison, complete"| whole
  hook["Webhook: a notice"] --> inbox[("inbox")]
  sync["Sync by id"] --> inbox
  inbox -->|"event seal, way fetch"| whole
  whole["the dataset's whole slice: one read, its position"] -->|"each record by slice_of"| s1["slice: shop 1"]
  whole --> s2["slice: shop 2"]
  s1 --> seal["seal: tickets, newest wins"]
  s2 --> seal
  seal -->|"deliveries per route and slice"| routes["routes"]
```

## Goals / Non-Goals

**Goals:** a poll, webhooks and a scheduled full comparison on one polled dataset, each making the same
versions; read once for `partition=` splits, a pushed dataset's comparison included; the comparison's schedule
as a dataset setting; a moved record never delivered older-last; sync by id on such a dataset; the page shows
the triggers.

**Non-Goals:** the SAP feed's move and a comparison started by hand (#227); triggers on a dataset read from a
table of slices; a `Full()` dataset split by `partition=`, whose plan still fails for good, saying so.

## Decisions

### 1. Two optional lines on a polled dataset

`change=Cursor(...)` stays the main way. `pushes=Events(secret=..., signature=...)` adds webhooks and
`compare=Compare(schedule="0 2 * * *")` a full comparison. Both are refused, when the dataset is made, on a
dataset whose change is not a cursor, and on one read from a table of slices. The catalog keeps them beside
`change`, and marks the dataset as taking events by key when either is given and its source fetches, so the
inbox, the webhook receiver and sync by id take it as they take a pushed dataset. `fcon check` refuses webhooks
whose source can't fetch by id, and a comparison whose source can't list every record or fetch by id.

*Rejected:* a list of ways, `change=[Cursor(...), Events(...)]`. It hides which way is the main one and which
schedule is whose, and every reader of `change` would have to learn lists.

### 2. A comparison is a run of its own, started by the dataset's schedule

The dataset setting `full-comparison-schedule`, present and unused until now, holds the comparison's schedule:
its code value comes from `compare=`, an operator overrides it, clears it back, or sets it to none. The
scheduler makes an entry for each flow whose dataset declares a comparison and has a schedule in force; its
runs are marked as comparisons (a new column on runs, `is_comparison`). The flow's switch, pause, overlap and
catch-up apply to them, counted apart from the poll's runs, so a running poll never makes a comparison start
skip. The plan of a comparison run reads the dataset complete, by its own way, with the trigger `comparison`.
The setting is refused on a dataset that declares no comparison, saying so: a pushed dataset of today is still
compared on its flow's schedule.

A slice may now have one open run seal task for its polls and one for its comparisons, besides its event seal:
the unique rule on open seal tasks takes whether the task is a comparison. Otherwise a comparison's seal,
queued for as long as the comparison reads, would hold up every poll's plan, against ADR 0054 ("polls continue
while a comparison runs"). The source fetches by id, so tickets order whatever the two seals find.

*Rejected:* a second flow for the comparison (more flows to run, and records read twice, #164 point 1); a
comparison as a task of the poll's run (the run's page, overlap and catch-up would mix the two).

### 3. Read once, through the dataset's whole slice

The plan of a poll of a dataset split by `partition=` makes one read task on the dataset's whole slice, its
values empty. That slice keeps the poll's position, as the one slice of an unsplit dataset does; the read opens
its version there first, as its lock, and sorts every record into the slice its values say. A comparison is a
complete read of the whole slice and of every slice the dataset has; a slice it finds for the first time gets
a changes-only version, as nothing was held there. A pushed dataset's comparison does the same over its
buckets. R3.9's rule becomes the read's: a complete read is refused when it kept nothing in all its slices
together, since one source read once may rightly leave a slice empty.

*Rejected:* a read per slice that lists everything and keeps its own (today's comparison per bucket: the
source read once per slice); a read task per slice fed by one host (several tasks sharing one stream, with no
single place to fail or resume).

*Accepted cost (#164 point 3):* a read that fails holds up every slice until its retry.

### 4. An event whose key can't say its slice waits in the whole slice

A key decides its slice only for a split by the key's hash. For a split by a field's value, a day or a month,
the inbox keeps the event in the dataset's whole slice, and that slice's event seal fetches the record and
sorts it into its slice. A "not there" answer for a key the hub never held is noted in the whole slice. Sync
by id, webhooks and the hub asking again all follow the one rule.

A delete noted in the whole slice for a record held in another slice moves the record's state to the whole
slice, and that version names the old slice as moved from, so decision 5's wait orders the delete after the
record it deletes (found by the race test).

*Rejected:* refusing webhooks on such a split (#227's prices are split by sales area and take webhooks);
looking up the slice the hub holds the key in (a key it doesn't hold still needs a home, so two rules for one
job).

### 5. A moved record's delivery waits for its old slice (fault test first)

The fault test runs version 1 of order 1001 still being sent from slice A while version 2 is sent from slice
B. Each block is checked against what the route holds before it is sent, but two blocks in flight together
pass that check both, and the older can land last. So a delivery of a version whose records moved from other
slices waits, as it waits in its own slice, behind every earlier delivery of the route in those slices that is
not done for ordering. The wait goes both ways for one applying: a delivery in the old slice, a replay of
its last version included, waits while a delivery of the new slice that moved records from it is applying;
of two applying at once only the later waits, so two never wait for each other. An operator's skip of a
delivery that waits for one of another slice is refused until that one is done: skipped, it would no longer
hold back the later deliveries of its slice. A delivery an operator makes of an older copy out of line, rare
(a replay, or a set-aside record sent again), and a delivery of any other slice of the route wait for each
other while one is applying (of two applying, the later waits): such an older copy names no move, nor does a later version once the move between was skipped. While one waits for
its turn, with nothing earlier of its own slice in front of it, later deliveries of the route's other slices
wait behind it, so a busy route can't keep it waiting forever. A delivery of a slice's state names no move
either (a route's start or catch-up, or a delivery that superseded a failed one): it and a delivery applying in
another slice at an earlier commit wait for each other. At one commit a record is in one slice, so a route's
starting deliveries never wait for each other. A delivery skipped or superseded no longer holds its slice's
line, so what it waited for in other slices passes to the later deliveries of its slice, back to the slice's
last applied one. In the slices records moved from, only a delivery at an earlier commit counts. Its page
names the delivery it waits behind.

The seal, not the read, says where a record moved from: a read notes the slice it found the record held in,
but another read sealed meanwhile may have moved it, and a delete noted in the whole slice did not know its
slice. The seal writes its own word into the block's row, and a slice's snapshot follows that.

*Rejected:* a wait per key (each delivery would have to list its keys for others to look up); one delivery
line per route for the whole dataset (one stuck slice would hold up all of them, always, against #164 point 3).

*Accepted cost:* while the old slice's line is stopped (a failure waiting for a person), the new slice's line
waits too; the runbook says what to do.

### 6. Sync by id on a polled dataset that takes events by key

The dataset marked as taking events by key (decision 1) is offered sync by id as a pushed one is. Its reads
note the tickets of every answer and its seals ask again when unsure (#208 decision 1), because its polls,
fetches and comparisons overlap. A plain polled dataset still can't be synced.

Where the source fetches by key, a delete a read's own blocks report is only a candidate (convention 21): a
complete read leaves it to its check of what its list lacked, which fetches each record; a poll of a dataset
that takes events by key asks for it again through the inbox, so only the fetch's clear "not there" deletes.
A split dataset's read of its whole slice reads the whole source, so its deletes are taken this way too, not
refused as a slice's would be. A comparison through the whole slice works out its missing records across
every slice of the dataset, a slice found after its slices were counted included. A delete moved to the whole
slice is sent with the record's last content in the slice it moved from, so the route's transforms get it.

A deployment may add or take away `pushes=` and `compare=` while reads are open or events wait. Each read
keeps what its own version says, and the edges between are closed, rather than a switch refused (a scheduled
poll would rarely leave a gap for one):

- a read of a version whose dataset takes no events by key notes no tickets of what it finds unchanged, so it
  and a read of another way (a fetch, a comparison) never hold a slice together: whichever opened second
  steps back and tries again, as when a read of its own way holds it; a slice a read meets as its records come
  is checked as those it opened first, before anything of it is sealed; an event seal's read left open, of
  any way, is cleaned up by the read it holds back;
- a poll whose seal is unsure of a record, when the definition in force no longer takes events by key to ask
  for it again, fails without being sealed: its position stays, and its next poll reads the record again;
- events waiting when the dataset no longer takes events by key are set aside, by their seal or by the
  sweeper, saying so: sync the record again once its code takes events, or its next poll brings the change.

## How it is undone

The migration only adds: an optional-by-default column on runs, and two unique indexes widened by one column,
replacing the narrower ones (no data removed; the previous release names no index in its `ON CONFLICT DO
NOTHING`, and all its rows have the new column's default). A package without `pushes=` or `compare=` runs as
before, so taking the two lines out of a flow's code switches the feature off for that dataset.

## Threats

- **Webhooks to a polled dataset** go through the same receiver: the signature is checked with the dataset's
  secret before anything is stored, the size and event rules are the same, and the event is only a notice: its
  record content is dropped and the source is asked. Nothing new crosses the edge.
- **The comparison's schedule** is an operator setting, checked as every schedule is, by operators and above,
  audited as every setting change is.
- **Sync by id** keeps its rights (operators and above), its 100-id limit and its audit record.

Checklist (`security-baseline`): input checked at the edge (unchanged receiver, schedule parser); no new
secret; every new query carries the tenant from the context; no new right; audit unchanged.

## Risks / Trade-offs

- **Many slices in one read.** Each block opens a version in every slice it meets; a block of 5,000 records
  over 300 sales areas writes 300 small blocks. Accepted: the speed prototype's block size stays, and a split
  that wide is rare.
- **The whole slice shows on the dataset's page** with no records. It is named "All" and kept, because it
  holds the poll's position; the slices list leaves it out while it has no records.
