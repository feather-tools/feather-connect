## Why

Some work the hub does can be tried for ever, or wait for ever, without telling anyone (#202 group 2,
#264). An event whose seal kills its worker each time is sealed again and again. A delivery whose task
failed for good stays "being sent" and holds its slice. Events of a dataset taken out of the code wait
for a seal that never comes. A read behind another read that is stuck waits without end. And an undo
that gets stuck has no way out but the database. The owner agreed the designs on issue 202 on
29-Dec-2026 (group 2); #264 joined this change on 02-Jan-2027.

What people get: each of these either goes on by itself or stops, saying what is wrong and what to do
(R6.15). An operator can try a stuck undo again, or give it up, from the delivery's page or the API.

## What Changes

- **A. An event that crashes its worker every time (#258).** A seal that is lost counts against the
  events it held: its worker died, was stopped, or its database kept failing. Once one is lost, the
  slice's events are sealed one at a time, so the one at fault is found alone. An event's third lost
  seal sets it aside, saying why, and the slice's other events go on. The same count ends a seal that
  fails for good and is then added again with its window started over.
- **B. A delivery left waiting after its task failed.** When a deliver task fails for good, its delivery
  fails too, saying what happened and what to do: retry it, or skip it once the destination is checked.
- **C. Events of a dataset taken out of the code.** They are set aside with "this dataset is no longer
  in the code", and shown with the dataset's set-aside records.
- **#264. A read behind a stuck read.** Waiting for another read of the same way spends no try while
  that read may still be running. Once it has held the slice for longer than twice the read time limit,
  each wait spends a try, and the last fails the read, naming the read it waited for and what to do.
- **D. A stuck undo (#209).** "Try the undo again" and "Give up the undo" go on the delivery's page, the
  API and `fcon deliveries`, for operators and above, always with a reason, audited. Giving up says that the destination
  may be left half undone.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: a stuck undo is tried again or given up by an operator.

## Impact

- A migration that only adds: `fcon.inbox_event.worker_crashes`.
- The delivery's page, the API and `fcon deliveries` gain two actions. No new setting.
- How we know it is broken: each case logs, with its task and tenant, what it set aside or failed and
  why; the set-aside records and the delivery's page say what to do. `docs/runbook.md` gets an entry for
  an event set aside after lost seals, a delivery failed with its task, events of a dataset no longer in
  the code, a read behind a stuck read, and a stuck undo. No new alert.
