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
  whole["the dataset's whole slice: one read, its position"] -->|"each record by slice_of"| s1["slice: bucket 0"]
  whole --> s2["slice: bucket 1"]
  s1 --> seal["seal: tickets, newest wins"]
  s2 --> seal
  seal -->|"deliveries per route and slice"| routes["routes"]
```

## Goals / Non-Goals

**Goals:** a poll, webhooks and a scheduled full comparison on one polled dataset, each making the same
versions; read once for a split by the key's hash, a pushed dataset's comparison included; the comparison's
schedule as a dataset setting; sync by id on such a dataset; the page shows the triggers.

**Non-Goals:** the SAP feed's move and a comparison started by hand (#227); triggers on a dataset read from a
table of slices; a `Full()` dataset split by `partition=`, whose plan still fails for good, saying so; a
polled dataset split by a value, a day or a month, read once, and records moving between slices (#250).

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

### 3. Read once, through the dataset's whole slice, for a split by its key's hash

The plan of a poll of a dataset split by its key's hash makes one read task on the dataset's whole slice, its
values empty. That slice keeps the poll's position, as the one slice of an unsplit dataset does; the read opens
its version there first, as its lock, and sorts every record into its bucket. A comparison is a complete read
of the whole slice and of every slice the dataset has; a slice it finds for the first time gets a changes-only
version, as nothing was held there. A pushed dataset's comparison does the same over its buckets. R3.9's rule
becomes the read's: a complete read is refused when it kept nothing in all its slices together, since one
source read once may rightly leave a slice empty.

*Rejected:* a read per slice that lists everything and keeps its own (today's comparison per bucket: the
source read once per slice); a read task per slice fed by one host (several tasks sharing one stream, with no
single place to fail or resume).

*Accepted cost (#164 point 3):* a read that fails holds up every slice until its retry.

### 4. Splits by a value, a day or a month are left for #250

A key decides its slice only for a split by the key's hash. A polled dataset split by a field's value, a day
or a month can have a record move between slices, and the review rounds kept finding orderings across slices
where an older copy could land last. *Owner, 29-Dec-2026:* such splits leave this change for #250 (M1.1),
with a design of their own. Here they stay refused as before: `pushes=` and `compare=` are refused, when the
dataset is made, on a dataset split by anything but its key's hash (`triggers-on-split`), and the plan of a
poll of a dataset split by a day, a month or a value fails for good, "not built yet". So such a dataset takes
no events, no sync by id and no comparison, and every record keeps one slice for good.

### 5. Deliveries of a slice, and what a check at the start covers

A record never changes slice on the datasets this change reads, so each route's slices keep their own lines,
side by side, as before. Within a slice the commit order stays, and the start checks it every time a delivery
starts or resumes. A delivery waits behind an earlier one of its slice not done, unless it has started, and
behind another one sending: applying, or reversing, as a reverse sends too. It also waits behind a later
delivery of its slice that failed after a try: that one may have written with nothing recorded, which the
check before sending can't see, so the operator retries it or skips it. A replay or retry requested while such
a failure stands is refused at once in the same words, and a replay while a newer delivery of the slice is
reversed.

The check before sending compares any piece of a record, since a transform may split it, and a change sent
that nothing went out for (a confirmed delete or the route's own `Delete()` with nothing at the destination,
or a record the route skipped) still notes its commit for the key. Every sender (the worker, an approval, the
command line) takes a block's changes through that check and records it through the one function that notes
this; a test reads the code so that no sender goes round it. A forced copy carries the forced delivery's
commit, or its own when newer: read as current when sent, it is as new as every commit sealed before the force
push, so a later note that the route sent nothing of it never keeps it out.

*Owner, 29-Dec-2026:* the first build of this change made a route whose records can move apply one slice at
a time; ten review rounds kept finding orderings across slices it did not close (writes still in flight past
an expired lease, whole-slice replacement, failed tasks with unrecorded writes). That rule and everything it
needed left with the splits, for #250.

### 6. Sync by id on a polled dataset that takes events by key

The dataset marked as taking events by key (decision 1) is offered sync by id as a pushed one is. Its reads
note the tickets of every answer and its seals ask again when unsure (#208 decision 1), because its polls,
fetches and comparisons overlap. A plain polled dataset still can't be synced.

Where the source fetches by key, a delete a read's own blocks report is only a candidate (convention 21): a
complete read leaves it to its check of what its list lacked, which fetches each record; a poll of a dataset
that takes events by key asks for it again through the inbox, so only the fetch's clear "not there" deletes.
A key-hash split's read of its whole slice reads the whole source, so its deletes are taken this way too, not
refused as a slice's would be. A comparison through the whole slice works out its missing records across
every slice of the dataset, a slice found after its slices were counted included.

A deployment may add or take away `pushes=` and `compare=` while reads are open or events wait. Each read
keeps what its own version says, and the edges between are closed, rather than a switch refused (a scheduled
poll would rarely leave a gap for one):

- a read of a version whose dataset takes no events by key notes no tickets of what it finds unchanged, so it
  and a read of another way (a fetch, a comparison) never hold a slice together: whichever opened second
  steps back and tries again, as when a read of its own way holds it; a slice a read meets as its records come
  is checked as those it opened first, before anything of it is sealed; an event seal's read left open, of
  any way, is cleaned up by the read it holds back; an event seal stepping back counts a try against its slice's
  events, not its task, so a task added again finds their tries, and they are set aside once the dataset's
  `retry-for` has passed;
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

- **Many slices in one read.** Each block opens a version in every bucket it meets. Accepted: a key-hash split
  has few buckets.
- **The whole slice shows on the dataset's page** with no records. It is named "All" and kept, because it
  holds the poll's position; the slices list leaves it out while it has no records.
