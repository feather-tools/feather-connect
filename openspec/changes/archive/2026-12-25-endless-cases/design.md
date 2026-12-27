## Context

A read's tries (6 by default) and a delivery's order are decided already (#42, #36). This change
decides only what counts as getting on, and who takes over a delivery when its flow leaves.

```mermaid
flowchart LR
  switch["switch taken live"] --> q{"is the delivery's route<br/>still in the code?"}
  q -- "yes, under another flow" --> move["its task moves to that flow<br/>and the new version"]
  q -- no --> skip["delivery skipped, saying why;<br/>its task cancelled"]
  worker["worker starts a delivery<br/>whose route has left"] --> skip
```

## Decisions

### 1. A read gets on only when its next try starts further on

A read stopped over its time limit has its open versions cleaned up, so the blocks it wrote are
gone and the next try starts from the slice's position again. Only a read of changes that sealed
part of the way (every 200,000 changed records) moves that position. So a stopped read spends its
try unless the slice's position moved during the attempt.

Rejected: spending a try every time (a first load of several hours, which gets on between tries and
finishes today, would fail after six); counting blocks written, as before (blocks thrown away are
no progress, which was the bug); keeping the read's open versions across tries, as a wait for a
budget does (a larger change, and a source that hangs at one place would still have to be bounded).

### 2. A waiting delivery's task moves to the new version; the delivery does not change

The task takes the route's flow and version as they are after the switch. The delivery keeps its
place in its slice's order, its blocks done and its block size, so nothing is sent twice (Q-04) and
no older version passes a newer one (Q-19). A task waiting for a call budget is queued, to ask the
budget the new version names.

Rejected: cancelling the task and adding a new one (loses the wait before its next try and the
crashes counted); letting the old version send it (the old flow's code would run after the
operator switched it away).

### 3. A delivery whose route left the code is skipped

Nothing can send it: a delivery starts only for a route in the code. A route that comes back
starts from its dataset's current state (ADR 0034), which holds every record there is. As at any
start of a route, a record deleted meanwhile is not named, so it stays at the destination; the
reason and the runbook say so. An undo not finished is given up, saying to finish it at the destination.

Rejected: failing it (a retry could never work, and a failed delivery would block the route's slice
when the route comes back); refusing the switch while such deliveries wait (the operator could not
drop a route whose destination is gone for good).

The same goes for a delivery whose route now reads another dataset (the route starts from that one's
state), and for changes whose route now replaces whole slices: sent as they are they would remove
the records that did not change, so a catch-up sends the slice's current state instead.

A worker makes the same decision when it starts a delivery whose route has left, so a flow that
stayed, or a task already started, is covered too.

## Undoing it

No data shape changes. The version before runs on the same data.
