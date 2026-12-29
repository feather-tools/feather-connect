## Why

A run of a flow starts in four ways: its schedule, Run now on the dashboard, its data becoming
ready, and the day's run that holds pushed events. Each prepares its start in its own way. Run now
and readiness hold the flow while they look for a run still going; the schedule doesn't. So when
the schedule and Run now fire at the same moment, each can miss the other's run, and two runs of
one flow go at once, which the flow's overlap setting is there to prevent (issue 209, candidate 7;
the owner's decision of 29-Dec-2026).

What people get: two runs of one flow never start at once, whatever starts them. Nothing else
changes: overlap, skip and catch-up, runs by hand and by readiness never cancelled, comparison runs
counted apart from the others (#207), and the day's run, which never waits.

## What Changes

- One way to start a run: it holds the flow, looks for its runs still going, applies the overlap
  rule, and adds the run. The schedule, Run now, readiness and the day's run all go through it, and
  each says only why the run starts.
- The day's run neither waits nor counts as going, and is made once by its key, so it starts
  without holding the flow: it is started from inside reads and seals that hold another run.

Not in this change: the removal of `fcon data deliver` (candidate 2), which the owner allowed in
the same PR; it gets its own.

How we will know it is broken: the logs already name each start, skipped or queued, and whether it
waits behind the run before it. Nothing new to log, measure or alert on.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `running-work`: a start while the last run is going also promises that two starts at the same
  moment decide one after the other.
