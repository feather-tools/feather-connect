## Why

Nothing in Feather Connect may loop or wait forever: work that can't get on is stopped, and the
operator is told what to do (convention 19). Two cases break that rule (issue #179):

- A read that takes longer than its time limit is thrown away and started over, again and again,
  without ever counting as a failed try. Nobody is told, and the source is read for nothing.
- When a new version of a package without one of its flows is switched on, that flow's deliveries
  still waiting lose the work that would have sent them. They stay "waiting" for good, and hold up
  every later delivery of the same slice.

## What Changes

- **A read over its time limit uses up a try**, like any other failure for now. After the sixth it
  is failed, saying that each try starts over, and to raise the time limit or read less at a time.
  One long read still goes on without using up tries: a read of changes that stored part of what it
  read on the way, so its next try starts further on.
- **Deliveries waiting when their flow leaves go on, or end visibly.** Where the new version still
  has their route, under another flow, the new version sends them: in the same order, from where
  they were, nothing twice. Where the route is gone too, no code can send them, so each is skipped,
  saying why. If the route comes back, it starts from the dataset's current state; records deleted
  meanwhile stay at the destination, as at any start of a route.
- The same holds for a delivery whose flow stayed but whose route left, and for one already being
  worked on when the switch took effect.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `running-work`: a read that never fits its time limit fails, saying what to do.
- `package-switch`: what becomes of deliveries waiting when the switch drops their flow.

## Impact

- `fcon_server.worker.reads`, `fcon_server.worker.deliveries`, `fcon_server.registry.going_live`,
  and one new module, `fcon_server.delivery.left_behind`. No migration, no new setting, no API change.
- `docs/runbook.md`: a read that fails over its time limit; deliveries skipped by a switch.

How we will know it is broken: a read's attempts and its run show the failure and its reason; a
switch that settled deliveries logs one `fcon.worker` line with how many go on and how many ended;
a skipped delivery carries its reason. No new metric or alert.
