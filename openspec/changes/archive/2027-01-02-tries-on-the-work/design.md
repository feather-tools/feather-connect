## Context

The agreed design is #202 group 2 (owner, 29-Dec-2026) and #264 (in M1, beside build 9, 02-Jan-2027).
The checklist for the stuck undo is on #202 (option A). These decisions say how the count "sits on the
work itself": on the event, on the delivery, on the read it waits for, never on a task that can be made
again.

```mermaid
flowchart LR
  seal["event seal task"] -- claims --> ev[("inbox events<br/>worker_crashes")]
  next["the slice's next seal"] -- "takes back a lost claim:<br/>one more crash each" --> ev
  ev -- "third crash" --> aside[("set-aside record")]
  sweeper["sweeper's reclaim"] -- "deliver task failed" --> del[("delivery: failed")]
  op["operator, page or API"] -- "undo again / give up" --> del
```

## Decisions

### 1. A lost seal counts against its events, where the next seal takes its claim back

A seal claims its events with its task's claim token. A seal that ends normally lets them go, answered or
not; one whose worker died, was stopped, lost its lease or failed for good leaves them claimed. The next
seal of the slice takes back every claim not its own before it claims (it holds the slice's read lock),
and now counts one more `worker_crashes` on each event it takes back. While any waiting event of the
slice has a crash counted, the seal claims one event only, the first of them, so the one at fault is
found alone and the others go on once it is sealed or set aside. An event taken back for the third time
is set aside, saying its seal was lost three times and what to do.

This is also what ends the loop of a seal that fails for good: the sweeper adds a new seal for events
still waiting, and that seal's take-back counts against them, so they are set aside after three.

Rejected: counting crashes in `tries`, the count a failed seal's answer keeps. It sets the waits of
`RETRY_WAITS` and ends only after the dataset's `retry-for` (a day by default), so a crashing event would
take a day to be set aside; and its meaning, how often the source failed, would change. Rejected too:
counting at the sweeper's reclaim, which knows the task but not which events it held once another seal
has taken them.

### 2. A deliver task failed by the sweeper fails its delivery

The sweeper fails a task whose worker died three times (`CLAIMS_BEFORE_FAILING`). For a deliver task it
now fails the delivery too, in the same transaction, as a lasting failure saying its worker died three
times while sending it, and to retry it or skip it once the destination is checked. A delivery being
undone stays reversing, saying the undo is stuck, as a failed undo does (and then decision 5 applies).
The deliveries behind it still wait: the newest version wins.

Rejected: leaving the delivery as it is for an operator to find. It holds its slice with nothing to say
why, for ever.

### 3. Events of a dataset no longer in the code are set aside

The sweeper's scan for events waiting with no seal, and a seal that finds its dataset gone, set them
aside with "this dataset is no longer in the code", as they already do for a dataset that no longer takes
events by key (#207). Their set-aside records show them with the dataset.

### 4. A read waits for a read of the same way only while that read may still be running

The wait spends no try while the open read began less than twice the worker's read time limit ago: a read
past its own limit is stopped by its worker, so one open that long is stuck. After that, each wait
spends a try with a message naming the open version, since when it has held the slice, and what to do:
look at the task reading it, and cancel it if it is stuck. The last try fails the read with that message.

Rejected: counting the waits. A long read that is well would then fail the ones behind it.

### 5. A stuck undo is tried again or given up by an operator, with a reason

`operating.reverse_again` and `give_up_reverse` exist already; this adds the service that checks the
caller (operators and above, `ACT_ON_DELIVERIES`), the row version read and the reason, and the page
forms and API routes that call it, as Skip and Supersede do. An undo is stuck when the delivery is
reversing, says "the reverse is stuck", and no try runs or is still to come. Giving up leaves the
delivery applied; its reason says that the destination may be left half undone.

Rejected: one form with both buttons (option B on #202): a reason typed for one goes with the other
pressed by mistake.

## Risks

- The one-at-a-time seals after a crash slow that slice down until its crashed events are sealed or set
  aside: three seals at most for each. Other slices are not touched.
- A worker stopped by an operator while sealing counts a crash too. Three in a row for one event are
  unlikely, and the event is then set aside with what to do, not lost.
- Undone by reverting the code: the migration only adds a column with a default.
