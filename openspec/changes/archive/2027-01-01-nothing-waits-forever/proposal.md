## Why

The crash tests of #47 found that work can wait far longer than it should, or forever (issues 254 to
257, and #202's items 1 and 3). A slice with a queue of deliveries sends only two or three a minute,
however fast its destination is. A database that stops answering, a frozen worker or a frozen
scheduling server can leave work held or sent late. A database error that never clears is retried for
ever. The owner agreed the designs on issue 202 on 29-Dec-2026: group 3 (build 7) and group 1 (build 8).

What people get: a queue of deliveries goes as fast as its destination takes it, and nothing the hub
does waits without end. It either goes on by itself or stops, saying what is wrong and what to do
(R6.15, Q-01).

## What Changes

- **Build 7, a delivery goes as soon as the one in front is done (#254).** A delivery that waits behind an
  earlier one of its slice takes no worker's place. The delivery in front wakes it as it ends, and a
  sweep every half minute is the safety net.
- **Build 8, every wait gets a time limit (#202 group 1):**
  - A. Every database connection has a connect time limit and keep-alive checks. A worker judges by
    its own clock that its claim has run out, and then stops that task's package at once (#256).
  - B. A package's process ends when its worker ends, however it ends. It checks a "send before"
    deadline the worker gives it right before each send (#255).
  - C. The scheduling server holds its turn as a renewed lease in the database, so another server takes
    over from a frozen one. Nothing scheduled for a few minutes is logged as an error, and shown (#257).
  - D. A database error that never clears is ridden out with growing waits, up to a limit an operator
    can change (15 minutes by default). Then the work fails for good, saying what is wrong and what to do.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: a slice's next delivery goes as soon as the one in front of it is done.

## Impact

- `fcon_server`: the delivery ledger and deliver tasks, the worker's deliveries, reads and event seals,
  the sweeper, the scheduler's leadership, the store's connections, the renewal; `fcon_sdk.boundary`'s
  host process; the worker's settings.
- A migration that only adds: the scheduler's lease, and when a task's database errors began.
- How we will know it is broken: a missed wake-up caught by the sweep is logged as such; a claim given
  up by the worker's clock, a package stopped with its worker, a scheduler taken over, nothing scheduled
  for a few minutes, and work failed after its database errors lasted too long are each logged, with
  what to do in `docs/runbook.md`. The crash tests of #47 (`test_crash_weak_spots.py`) pass.
