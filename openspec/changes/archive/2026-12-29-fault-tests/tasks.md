## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The shop and the warehouse as one program outside the hub (scripts/outside_systems.py): requests noted in order, changes that took effect noted apart, any request held until let go; a check that a warehouse which recognises no repeat shows a double (design 2)
- [x] 1.2 A relay (scripts/relay.py) that slows, cuts, silences or keeps back answers, between the shop and the server, and between the hub and its database (design 3)
- [x] 1.3 A hub that can be killed and started again (pages/crashes.py): servers and workers by name, the worker that holds a given request found; a worker killed with its packages' processes, as a container's end does (they run in sessions of their own, so each is found first); a scenario's own Postgres in Docker on a fixed port, killed and started

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.0 The scenarios' real times measured with the first of each kind, before the rest is written (design 4)
- [x] 2.1 crash-recovery: everything killed right after the answer (S1)
- [x] 2.2 crash-recovery: an event with no answer, killed before and after it was kept (S2, S3)
- [x] 2.3 crash-recovery: a worker killed while it asks, reads, changes and waits for the answer (S4 to S7)
- [x] 2.4 crash-recovery: a comparison of 20,000 orders, its worker killed while it reads and while it sends, an event arriving (S10, S11; design 4a)
- [x] 2.5 crash-recovery: everything killed while a price waits for approval, and just after it is approved (S12, S13)
- [x] 2.6 crash-recovery: the database killed and started again (S8)
- [x] 2.7 crash-recovery: a slow connection to the database (S9)

## 3. What no scenario drives — tests in files of their own, `packages/fcon-server/tests/test_crash_*.py`, on `crash_kit.py`

- [x] 3.1 T7, first: the six weak spots of `design.md` tried, each with a test that shows it or shows it doesn't happen. A new one gets an issue, drafted for the owner before it is filed; each test that shows one is marked expected to fail, naming its issue
- [x] 3.2 T8: the kit itself: its own killable connections and deliveries, a kill after a write and before the next, a kill in the thread that renews the lease, a frozen worker, the outside program inside pytest, no expected failure without an issue
- [x] 3.3 T1: a kill around each database write of: a webhook's request, a run started by readiness, a plan, a poll sealed in parts, its seal, a comparison's list, its questions for missing records, its seal and its delivery of several blocks while an event comes, a sync by id, work that parks for a call budget, a delivery of several blocks, one with a child waiting for its parent, one held for approval, its approval whole and in part, its rejection, a newer change waiting behind it, a route's first, one of a record that moved slice, a reverse, a force push, a set-aside record sent again. For deliveries, at least one kill after the warehouse acted. After each: every change took effect once, the newest last, no work left
- [x] 3.4 T2: real workers killed while they hold each kind of task: a read, a fetch and a delivery held by the outside systems, a plan and a seal held on a database lock; another finishes all of it
- [x] 3.5 T3: a read, a delivery and an event's seal that kill their worker every time end failed, saying so, while another package's work goes on (A and F: expected to fail); a worker frozen past its lease, during a read and just before a send, wakes up: nothing more in the hub, nothing older at the warehouse (C)
- [x] 3.6 T4: each of the five ways a destination recognises a repeat, killed between its write and the hub's record: took effect once
- [x] 3.7 T5: the scheduling server killed; frozen with its connection dropped, then woken: each start has one run and the old one starts none; frozen with its connection open (E); servers with clocks minutes apart, before and after a takeover
- [x] 3.8 T6: the connection to the database cut in the middle of a read, a seal and a delivery; silent for 10 seconds, and for longer than a lease (D), while connecting, in mid-query and on the scheduler's own connection
- [x] 3.9 T9: each new test shown to fail when the rule it guards is broken by hand (the lease check, the unique block row, the event's id), noted here. Done by hand on 29-Dec-2026, each broken alone and put back: the claim's token unchecked (a woken worker writes what another had done), blocks already done sent again, an event's id taken twice, a block never marked as maybe sent (posted twice). A term left unchecked went unnoticed: the unique key of a run's start holds by itself too

## 4. The long run that measures durability (design 7)

- [x] 4.1 `scripts/durability_run.py`: the load (events, polls, comparisons, approvals), the failures from a seed, the wait until quiet, the comparison and the report as text and JSON; its pure parts with tests of their own; one real run of 2 minutes marked `docker`
- [x] 4.2 `.github/workflows/durability.yml`: weekly for an hour, and by hand; the report kept with the run
- [x] 4.3 A first full run; its numbers in this file and `docs/runbook.md` (what each means, what to do when one is not 0); one line in the release checklist of `AGENTS.md`. Done on 29-Dec-2026 (seed 193587): passed, all five counts 0, 34 failures, 51,857 changes; recovery 41 minutes in the middle, from weak spot G, which 12 minutes of the same load with no failure shows too (341 waiting at the end)

## 5. Completion

- [x] 5.1 The new scenarios pass, zero pending or undefined steps; the times recorded for the shards, and the merge queue's extra time measured
- [x] 5.2 Every end-of-change check of the Python column passes for the files the change touches; the new tests five times in a row with no failure
- [x] 5.3 Docs: `docs/requirements.md` (R6.1, Q-04, Q-05: Done, or Partial naming the issue of each weak spot shown), the acceptance suite's README
- [x] 5.4 The code review (AGENTS.md § Review guidelines), at most three rounds, its findings triaged
- [x] 5.5 `main` brought in, #207 with it if it has merged, and the crash tests run again; then the sentence in `deliveries` corrected, with the owner's yes (proposal, Modified Capabilities), or left to a small change after #207. Left: #207 has not merged
- [x] 5.6 The owner has seen each fault found (filed on their word as #254 to #258); review videos watched (none: these scenarios open no page, and the browser could not be downloaded where this was built); the specs synced and the change archived as the branch's last commit
