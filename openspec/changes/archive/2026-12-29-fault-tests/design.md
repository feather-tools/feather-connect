## Context

Issue 42 settled how the engine survives a crash: a task may run more than once, its effect and its
"done" are written together, a worker holds a task for 30 seconds at a time (its *lease*) and renews it every 10,
and what reaches another system carries a key that makes a repeat harmless. Its fault tests are issue
47. Tests that came with other issues already simulate a kill: `fault_kit.py` cuts a worker's
database connection after a chosen transaction (#206, #208). They cover an event's seal, a
comparison's read and a comparison's seal.

```mermaid
flowchart LR
  shop["Shop"] -->|1. webhook, 2. answer| inbox[("inbox")]
  source["Source system"] -->|5. read| read["Read, dataset's transform"]
  clock["Scheduler"] -->|3. run, 4. plan| read
  inbox -->|6. fetch by key| source
  read -->|7. seal| version[("version and its deliveries")]
  version -->|8. route's transform, 9. approval| send["Deliver, block by block"]
  send -->|10. write, 11. answer| dest["Destination"]
  send -->|12. record it, next block| version
```

**The rule at every step:** the hub's own writes are all-or-nothing, so a kill inside one is the same as
a kill just before it. That leaves two moments to test around each write: just after it, and just before
the next. They differ whenever another system is called in between, and that is the moment no database can
settle: the other system has acted and the hub doesn't know it yet (steps 2 and 11).

### The whole path

"Simulated" is a cut database connection inside the test; "real" is a process killed by the operating system.
S1 to S13 are this change's scenario runs: S4 to S7 a killed worker's four moments, S8 the database restart, S9 the slow connection,
S10 and S11 the long comparison (reading, sending), S12 and S13 an approval (before, after); T1 to T9 its test groups (`tasks.md`).

| # | Step | What can fail | What must happen | Proved today | New proof |
|---|---|---|---|---|---|
| 1 | A webhook arrives | Server killed before the event is kept | Nothing kept, no answer; the shop sends it again and it is taken | No crash test | S2, T1 |
| 2 | The hub answers | Server killed after keeping it, before the answer arrives | Sent again under the same id, it is counted as a repeat | A repeat without a crash (webhooks) | S3, T1 |
| 2 | | Everything killed after the answer | The event waits in the inbox and goes on | No crash test | S1 |
| 3 | A scheduled run starts | The server that schedules dies | Another takes over; each start gets one run | Servers stopped, not killed; a broken lock connection ends the lead | T5 |
| 3 | | It freezes and wakes up | Another takes over; the old one starts no run | A passed term starts nothing | T5; weak spot E |
| 3 | A run readiness starts | The server is killed while it starts it | Started once | A server stopped | T1 |
| 4 | Plan | Worker killed | Planned again, once | Lost lease only | T1, T2 |
| 4 | Work waiting for a call budget | Worker killed as it parks or wakes | Goes on from where it waited | No crash test | T1 |
| 5 | A normal scheduled poll, with the dataset's transform | Worker killed between pages or in the transform | Read again from the last sealed point; nothing half-read is kept (#136 will save more of it) | No crash test | S5, T1, T2 |
| 5 | A long comparison: every record listed, then each one missing asked for by its key | Worker killed while it lists, or while it asks | The list starts over, since only a whole list shows what is gone; events go on meanwhile | Simulated, one order | S10, T1 |
| 6 | Fetch the record an event names | Worker killed while the source is asked | Asked again; the newest answer wins | Simulated | S4, T2 |
| 7 | Seal: the version and its deliveries, in one write | Worker killed before or after | All of it or none; deliveries made once | Simulated, an event's and a comparison's seal | T1, T2 |
| 7 | A route's first delivery; a sync by id (a record that moved to another slice waits for #250, which builds such moves again) | Worker killed around it | Made once, with its seal | No crash test | T1 |
| 8 | The route's transform | Worker killed | Runs again; nothing has left the hub yet | A crash of the package only | S6 |
| 9 | A change held for approval | Everything killed while it waits, or as it is being held | Still waits, held once; nothing of it is sent | No crash test | S12, T1 |
| 9 | Its decision: approved, approved in part, rejected | Server killed around the decision, worker killed around the sending | Sent once, or never; what waited behind it goes next | No crash test | S13, T1 |
| 10 | Send a block | Worker killed before the destination acted | Sent by another worker | The package ending itself, from the command line; resuming between blocks (inner tests) | S7, T1 |
| 11 | The destination has acted, the hub doesn't know | Worker killed before the answer, or before it is recorded | Sent again, marked "maybe sent"; the destination recognises it | As above | S7, T1, T4 |
| 12 | Record the block; then the next one | Worker killed after it, between blocks | The next block only; a recorded block is never sent again | As above | T1 |
| 12 | A comparison's many changes, sent block by block | Worker killed after some blocks, an event for one of its orders waiting | Goes on at the first block not recorded; the event's newer copy goes after it | No crash test | S11 (an event for an order beside them), T1 |
| 12 | The last block frees a child record waiting for its parent, and ends the delivery | Worker killed around it | The child freed once, in the same write; the slice's next delivery looks again every 30 to 60 s | No crash test | T1 |
| — | Reverse, force push, a set-aside record sent again | Worker killed at any point | Finished by another; undone or sent once | No crash test | T1 |
| — | Any step | Work that kills its worker every time | Failed at its third dead worker, saying so; other work goes on | The count alone | T3; weak spots A and F |
| — | Any step | A worker freezes, its task is given to another, it wakes up | It writes nothing more in the hub, and nothing older at the destination | One late "done" | T3; weak spot C |
| — | Any step | Database killed and started again | Goes on; at most one more try each | None | S8 |
| — | Any step | Slow, cut or silent connection | Goes on; a worker that can't renew its lease lets the task go before another takes it | Renewals that fail at once | S9, T6; weak spot D |
| — | Any step | Servers' clocks differ | The same result | Workers only | T5 |

### Where "never twice" stops being the hub's alone

At step 11 no hub can know whether the destination acted. What it can promise depends on how the
connector says it is safe to repeat. T4 tests each way.

| The destination | A repeat after a crash | The limit |
|---|---|---|
| Updates by key (Postgres and DuckDB tables, most APIs) | Writes the same values again | No double, but it can't tell old from new: **a very late old write lands over a newer one** (weak spot C) |
| Keeps its write and a record of it in one transaction (appending to a Postgres or DuckDB table) | Finds the block done | That record is kept for 30 days |
| Knows an idempotency key (a number it remembers so a repeat is ignored) | Ignored | Only as long as it remembers keys |
| Knows our id on its records | Finds the record | Only where it refuses a second record of the same id |
| Can only be searched first (SAP documents, some web APIs) | Searched, then posted if not found | **If the first post is accepted but not yet visible, the search misses it and it is posted twice** (#220) |

A web API whose flow gives a way to create a record but none to update it answers a repeat with "I have it already". It isn't
doubled, but the hub sets the record aside as refused, though the API took it; T4 shows that as it is.

And three limits outside the hub:

- A sender must send again, under the same event id, when it gets no answer. An event never answered
  for and never sent again is not the hub's to keep; a scheduled comparison finds the change where the source can list its records.
- A database that loses writes it had confirmed, such as a switch to a copy that lags behind, loses those
  (Q-05 allows up to 5 minutes).
- A request already on its way to a destination when its worker dies can't be called back.

## Goals / Non-Goals

**Goals:** a proof for each row above; every failure reproducible on its own; no test that waits on
luck; the known weak spots shown by a test.

**Non-Goals:** fixing what the tests find; speed; crashes during installs and switches.

## Decisions

### 1. Three kinds of proof, each for what the others can't show

1. **Scenarios** kill real processes at the moments a person would ask about. Few, as each waits for a real lease to run out.
2. **A kill around every database write**, simulated, for each kind of work: once right after it, and once
   just before the next, when a source or destination has been called in between. Fast and complete: the test counts
   the work's transactions and kills around each in turn, so a step added later is covered without a new
   test. For deliveries it also checks that at least one kill fell after the warehouse had acted.
3. **Failures around the hub**: a small relay between the hub and its database that can slow, cut or silence it.

*Rejected:* real kills only (a kill around each of some 60 writes, at over a minute each, is hours, and
which write it hits is luck); simulated only (what we have: it can't show a process left running, a real
lease running out or a database that comes back); random kills in the merge queue (a failure that doesn't repeat blocks everyone).

### 2. The shop and the warehouse live outside everything that is killed

A small program the test owns plays both systems. It notes each request it gets in order, and,
apart from that, each change that took effect. So "sent again" and "took effect twice" are different
numbers, and only the second is a double. It recognises a repeat in the way the test asks for, or not at all, to
prove the test would notice a double.

*Rejected:* the simulators (they move to the private repository in #243, and don't tell the two
numbers apart); counting in the hub's own tables (the hub would be marking its own work).

### 3. A kill comes at a named moment, never after a sleep

The shop and the warehouse hold a request until the test lets it go. The test kills while it is held, so the moment is certain. To kill
the server before it keeps an event, the test holds a database lock that the write needs; to kill it before its answer
arrives, the relay keeps the answer back. A transform calls no other system, so the test package's own transform waits
on a file the test holds.

*Rejected:* killing after some milliseconds, which passes on a fast machine and fails on a slow one.

### 4. Real waiting only in the scenarios

A worker's lease lasts 30 seconds and the sweep that hands its task on runs every 30, so a real takeover takes
about a minute. A delivery has a second lease of its own; when that one ends last, the new worker waits
30 to 60 seconds more, so it can take over two minutes. The scenarios wait for it, with 3 minutes as the limit, 5 where the
database is the one that fails and 10 for a long comparison, which starts its list over. The build measures these first, and a limit that proves too tight goes back to
the owner as a changed scenario. Measured on 29-Dec-2026: a killed worker's order arrives in 45 to 60 seconds,
a killed comparison's in about 80, and twenty orders over a database a tenth of a second slower in 2 minutes. At a fifth
of a second, as first planned, they took five and a half, each posted once; so that scenario uses a tenth. The inner tests end the leases by hand, in either order, and run the sweep themselves.

*Rejected:* a setting for shorter leases, only for tests: it is product code, and the times would not be the real ones.

### 4a. How long a "long comparison" is

20,000 orders, 12,000 of them changed and 1,000 gone. What matters is how many parts a crash can fall between, and
this gives several of each: the hub takes the list in four blocks of 5,000, asks for the missing orders in
three requests (100, 500, 400), and sends the changes in three blocks. By default more than 100 deletes in a slice wait
for approval, so the scenario raises that limit and tests one thing. A larger list only adds more of the same blocks: a
million took 100 seconds just to seal when #206 measured it. The shop holds the list, and the warehouse a
block, so the kill always falls in the middle. The long run compares 100,000.

*Rejected:* a small list made slow (one block, so nothing to be cut between); an hour-long one (no more moments, and no merge queue could wait).

### 5. A fault found is shown, not fixed

A test that shows a fault is kept, marked as expected to fail with the issue's number, strictly: once the
fault is fixed the test passes, and that turns the run red until the mark is removed. The owner
sees each with the test's output before any product code changes. Every xfail names an issue; a check in the test
kit refuses one without. A fault that loses or doubles data in ordinary use (level 1) goes to the owner at once, not at the end.

*Rejected:* fixing in this change (#207 is changing the same code now); leaving the test out until it passes (the fault would be forgotten).

### 6. Files of its own, beside #207

`crash_kit.py` uses the hub and shop of `fault_kit.py` and never edits it. It has its own killable worker, since that
one runs no deliveries and #207 may change it. The scenarios are a capability
of their own, so archiving never meets #207's.

### 7. The long run, outside the merge queue

`scripts/durability_run.py`, like the restore drill, starts a Postgres in Docker, two servers and two workers,
and the outside program of decision 2. The shop changes a fixed set of 500 orders in many slices, 5 changes a second by webhook and 1 a second more
that only a poll finds; each change carries the shop's own number. Beside them:

- **Comparisons:** every 10 minutes, 100,000 other orders are compared in full, their list given over about a minute.
  About 5,000 changed since the last one, and a few in each slice were removed (too few to count as a mass delete), with no event, so only the comparison can find them.
- **Approvals:** 1 change in 100 doubles a price and waits. The program approves it after 10 seconds to 2 minutes, or
  rejects it (1 in 10), and newer changes of the same item wait behind it.

About every 90 seconds one thing goes
wrong, drawn from a printed seed: a worker or server killed with its packages, the database killed, the connection slowed or
cut. After an hour (a setting, for shorter tries), long enough for six comparisons, it stops the shop, the polls and the failures, runs one last comparison, decides what still waits for approval,
and waits until no work is left or due. Then it compares what
the shop sent with what the warehouse holds.

| Counted | Pass |
|---|---|
| **Lost**: answered for, or there for a poll or comparison to find, but its newest state never arrived; or approved and never sent | 0 |
| **Doubled**: one change, by the shop's number, took effect twice | 0 |
| **Sent without approval**: a change still waiting, or rejected | 0 |
| **Backwards**: an older change took effect after a newer one of the same order | 0 |
| **Stuck**: work failed, or still there an hour after the last failure (the longest wait between two tries). A poll or comparison that loses its worker three times is failed by design and the next one does its work: reported | 0 |
| Skipped: changes of one order kept together as one, so only the newest was sent (normal) | Reported |
| Sent again: requests repeated and recognised, per kill | Reported |
| Retried: pieces of work that needed another try, and the most any one needed | Reported |
| Recovery: from each failure until all that waited for it had arrived (median, 95th in 100, longest) | Reported |

It prints the numbers as text or JSON, and fails when one of the first five is not 0. Its failures leave out what a
known weak spot needs (a package left running, a frozen process, a silent connection) until that one is fixed, and the report names what it left out. A weekly workflow
runs it for an hour with a new seed, and it runs before each release. It is not part of the merge queue: it takes too long, and a random
failure should never block someone else's change. The same seed gives the same order of failures, not the same
exact moments, so a failure it finds becomes a test of kind 1, 2 or 3.

*Rejected:* a pass or fail from the tests alone (it can't show a trend, or how long recovery takes); in the merge queue; more load (this is about failures; Q-03 has its own tests).

## Weak spots expected

Found by reading the code for this plan and its review. T7 reproduced all six; the first full run found a seventh, G.

| | What | Effect | Where it stands |
|---|---|---|---|
| A | A delivery whose worker dies three times: its task is failed, but the delivery still says it is being sent (`engine/sweeper.py` `_RECLAIM`) | Not lost, but stuck: the slice's later deliveries wait, and it is not counted as failed. `fcon retry` on the task frees it | #202, item 3 |
| B | A post to a system that can only be searched first, whose worker dies before that system shows the post (`fcon_sdk/core/sending.py` `find_before_write`) | Posted twice. SAP documents, and web APIs searched first | #220, in M1.1 |
| C | An old write that lands late. A worker's process killed alone leaves its package's process running (`hosting/process.py`: nothing ties it to the worker), and it finishes the block it was sending; or a worker frozen just before it sends wakes up and sends | An older value over a newer one, or a second post after a search found nothing. In our container setup a killed worker takes its packages with it, which leaves the frozen worker | #255, new |
| D | A connection to the database that goes silent instead of closing: no time limit on the worker's connections (`store/pool.py` `OneConnectionEach`), while a renewal is only judged once its call returns (`worker/renewal.py`) | The worker doesn't let its task go at 20 seconds as designed, and its package goes on sending while another worker starts the same delivery. A task silent in mid-query keeps one of the worker's four places | #256, new |
| E | A server process that freezes while it schedules, its machine still running: the database sees its connection alive, so its lock stays (`engine/leader.py`) | Nothing is lost, but no server starts runs or hands on a dead worker's tasks until that process ends | #257, new; a frozen machine is noticed |
| F | An event whose seal kills its worker every time: the third failure ends the task, and the sweep adds a new one with a fresh count (`engine/sweeper.py` `add_missing_seal_tasks`) | It goes on for ever, killing a worker each time, and the event is never set aside (against R6.15) | #258, new |
| G | A delivery behind another of its slice looks again only after 30 to 60 seconds, and nothing wakes it when its turn comes (`worker/deliveries.py` `_wait`). Found by the first full run, not by reading | Nothing is lost, but a slice with a queue sends 2 or 3 deliveries a minute, whatever the load: at 8 new ones a minute the queue grows without a failure | #254, new |

## Risks / Trade-offs

- **The merge queue gets slower.** By about 3 minutes a scenario machine (about 20 now, stopped at 30). Measured in the build; if one would take over 5 minutes
  more, scenarios move to inner tests before the change is handed over.
- **#207 merges first and changes a step.** The tests check what arrives, not how. The kills after each write count the writes at run time.
- **A slice's queue may drain slowly.** A delivery behind another looks again only every 30 to 60 seconds. It
  did: the first full run took 43 minutes to clear 600 waiting deliveries (weak spot G, for the owner). The load stays as it is.
- **A test of silence can be read as our relay's doing.** It is: a silent database is played by a relay that
  accepts and never answers, as a database whose disk hangs does. A dead machine, which answers nothing at all, would be noticed
  sooner by some fixes than others; the issue for D says so.
- **The Docker scenario needs Docker** and fails without it, never skips, as the deployment ones do.

## Migration Plan

None: no product code, no database change.

## Open Questions

None. The owner took the long run, an hour long (29-Dec-2026).
