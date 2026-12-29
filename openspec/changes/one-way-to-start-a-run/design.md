## Context

Four places add a run: the scheduler's tick, Run now on the dashboard, readiness firing, and the
inbox's day's run. Run now and readiness lock the flow's catalog row before they read the flow's
runs still going; the scheduler only locks the going runs it finds, so when it finds none it locks
nothing. A scheduled start and a Run now at the same moment can then each read "nothing going"
before the other commits, and both plans start at once.

```mermaid
flowchart LR
    schedule[Scheduler tick] --> begin
    hand[Run now] --> begin
    ready[Readiness firing] --> begin
    day[Inbox: the day's run] --> begin
    begin["begin_run: lock the flow,<br/>read its runs going,<br/>apply overlap, add the run"] --> run[(fcon.run)]
```

## Goals / Non-Goals

**Goals:** one function every start goes through, which closes the double run; fewer lines; no
change anyone sees otherwise.

**Non-Goals:** changing an overlap, skip or catch-up rule; the plan task's shape; how a day's run
is found or closed.

## Decisions

### 1. The flow's catalog row is the lock every start takes

`begin_run` locks the flow's row, `FOR NO KEY UPDATE`, until the transaction ends, then reads its
runs still going and adds the run. Two starts of one flow at once decide in turn, and the second
sees the first's run. `NO KEY UPDATE`, not `FOR UPDATE` as Run now and readiness took before: an
insert of a run or task of the flow takes a key share on the flow's row (their foreign key), which
`FOR UPDATE` blocks. A worker adding tasks while it holds its run, against a start holding the flow
and waiting for that run, would deadlock.

Rejected: a unique index allowing one queued or running run per flow. The `queue` overlap keeps
several runs queued, so no such index holds. Rejected: an advisory lock. Run now and readiness
already lock the row, so the row is the one lock everyone knows.

### 2. A day's run starts without the lock

A day's run never waits and never counts as going, and its key (flow and day) makes it once. It
is added from `ensure_seal_tasks`, which reads and seals call while they hold their own run's row.
If it locked the flow there, a read holding run R and waiting for the flow, and a scheduler holding
the flow and waiting for R (to cancel it), would deadlock. So `begin_run` adds a day's run straight
away.

Rejected: lock it too, after looking it up first, so only the day's first event takes the lock.
That still deadlocks once a day, and costs more lines.

### 3. `begin_run` decides the overlap; each caller adds its own plan task

It takes the overlap the start obeys (`queue` by default, as Run now and readiness always use; the
scheduler passes the flow's, or `queue` for a missed start caught up `each`), cancels the going
runs for `cancel`, records the start skipped for `skip`, and gives back the run's id, its skip
reason and whether its plan waits behind a run still going. The caller adds the plan task with its
own package version and trigger.

Rejected: `begin_run` adds the plan task too. A day's run has none, the scheduler's carries its
trigger, and readiness reads the package version after the lock; passing all that in makes the
function longer than the lines it saves.

### 4. Runs going are one query, locked, of the run's own kind

The going runs are read `FOR UPDATE` (the scheduler's cancel names their row version, which a
worker's start could move otherwise) and filtered by the new run's slice and kind (poll or
comparison). Run now's old query left comparisons out, which is the same filter for a poll; the
readiness query had no kind filter, but a flow that waits for its data never gets a comparison
entry, so nothing changes there.

## Risks / Trade-offs

- [Run now and readiness now wait on a worker's transaction holding a going run] → those
  transactions are short (convention 13); the scheduler already waited on them.

## Migration Plan

No data change. Undone by reverting the PR.
