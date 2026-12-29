## Why

Feather Connect promises that a crash loses nothing and sends nothing twice (R6.1, R6.3, Q-04, Q-05).
Until now that rests on simulated crashes: a test cuts a worker's database connection after one of its
writes, for three kinds of work. No test kills a real worker or server while it holds work, restarts
the database, or slows the network. This change (issue 47) tests a failure at every step, from the
moment an event arrives to the moment its destination has answered (the owner, 29-Dec-2026: "wherever
it fails, it has to go to the next step. You shouldn't get lost, or you shouldn't do it in double").

What people get: proof, repeated before every merge, that the work goes on after a crash; a plain list of
what can't be promised, and why; and, if the owner takes the optional part, numbers for how durable the hub is.

## What Changes

Tests only. No product code changes.

- **Real crashes, as scenarios anyone can read**: the server killed just before and just after it
  answers a webhook; a worker killed while it fetches, polls, changes and sends orders; a worker killed
  half-way through a long comparison, and while the changes it found are being sent, with an event
  arriving meanwhile; everything killed while a change waits for approval, and just after it is approved; the
  database killed and started again; a slow way to the database. (The owner, 29-Dec-2026: not only the
  inbox events, but the normal polls, holds and long comparisons too.)
- **A kill after every single database write** of every kind of work not yet covered this way: planning,
  a poll, its seal, and deliveries of each sort, sent, approved, reversed and forced. This finds the
  gaps no one thinks of.
- **The other failures agreed on issue 42**: a server that freezes while it does the scheduling,
  a frozen worker that wakes up after its task was given to another, servers whose clocks differ, and
  work that kills its worker every time.
- **A silent or cut connection to the database**, shorter and longer than a worker may hold a task unheard.
- **Every way a destination recognises a repeat**, each killed between the destination's write and the hub's record of it.
- **Optional, the owner's to take or leave: a long run that measures durability.** Under steady load of events,
  polls, comparisons and approvals it kills, restarts and slows things at random for 30 minutes (an hour each week), then counts what was
  lost, doubled, delivered out of order, left stuck, sent again and retried, and how long each
  recovery took.

**What a failing test leads to.** The product is not changed here. A fault a test finds is brought to
the owner with the test that shows it, and filed as an issue. The test stays, marked as expected to
fail and naming that issue; it turns red by itself once the fault is fixed, so the mark must go.
Reading the code for this plan found six such weak spots, two of them already on issues 202 and 220
(`design.md`, "Weak spots expected").

Not in this change:

- Fixing any fault (each gets its own issue). A read that goes on from its last page (#136).
- Crashes while a package is installed or switched, or on the dashboard's own pages: they carry no event or record.
- A restore from a backup: the restore drill's (#128).
- Speed targets (Q-01 to Q-03, Q-18).

How we will know it is broken: these are the tests that say so. In the merge queue a failure blocks the
merge; a failed weekly run shows as a failed workflow on GitHub. Nothing new runs in the product, so
there is no new log, measure or alert.

## Capabilities

### New Capabilities

- `crash-recovery`: what happens to events, reads and deliveries when a server, a worker or the
  database stops without warning, or the connection to the database is slow.

### Modified Capabilities

None. One sentence of `deliveries` says more than any hub can keep: that after a crash nothing the
destination already took is *sent* again. What holds is that nothing *takes effect* twice. #207 is likely to
change that spec now, so its wording is corrected once #207 has merged (task 5.5), with the owner's yes.

## Impact

- New files only, but for lines in `docs/requirements.md` § 7 and 9 (R6.1, Q-04, Q-05), the acceptance suite's README
  and the two files of recorded test times.
- **Beside #207**, being built now: it changes the engine and `fault_kit.py`, so this change edits
  neither. Its tests are in files of their own and its scenarios in a capability of their own. Whichever
  merges second brings `main` in and runs these tests again. That also checks #207's new order of deliveries.
- **CI**: about 22 minutes more of scenarios, spread over the merge queue's 8 machines, so about 3 more each, and
  about 5 more of tests over its 4. These are estimates; the build measures them. No new library.
- **Optional part**: `scripts/durability_run.py`, its tests, a weekly workflow, a runbook entry and one line in
  the release checklist.
- Undoing it: remove the files.
