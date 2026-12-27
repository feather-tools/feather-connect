## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The events project: the listing shop also fetches an order by its key; its list can be held part way and let go; a listing shop without `fetch`; the shop system counts each ask
- [x] 1.2 The running-work project: a source read in full that can fetch, whose list can leave orders out; one that can't fetch
- [x] 1.3 Test setup that used `fcon data read` on a dataset a flow uses gets another way in, in test code only, never an exception in the product (the owner, 26-Dec-2026)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 events-and-readiness: a comparison is running and has read order 1001; the event's order reaches the warehouse meanwhile; the comparison is still running
- [x] 2.2 events-and-readiness: the comparison ends; the warehouse still holds the newer copy, and was never sent the older one after it
- [x] 2.3 events-and-readiness: an order made, and an order removed, during the comparison
- [x] 2.4 events-and-readiness: the shop was asked twice, and no event waits
- [x] 2.5 events-and-readiness: a record that keeps changing is set aside, saying so
- [x] 2.6 events-and-readiness: the check refuses a shop that can only list its orders; a schedule set by the operator fails, and the events go on
- [x] 2.7 events-and-readiness: the two existing comparison scenarios pass with the shop that also fetches
- [x] 2.8 running-work: a cancelled order is asked for and deleted; one the list left out is kept
- [x] 2.9 running-work: an incomplete list fails the run after 100 checks
- [x] 2.10 running-work: checks within a budget, each order asked for once
- [x] 2.11 running-work and project-commands: a source that can't fetch deletes nothing, and the check warns
- [x] 2.12 running-work: a killed command's slice is read again
- [x] 2.13 events-and-readiness: an event that says an order was deleted, trusted without `fetch` and checked with it
- [x] 2.14 stored-data: a read of a file into data a flow reads is refused
- [x] 2.15 running-work: an order the source always fails on is kept, and the rest delivered
- [x] 2.16 package-switch: a switch, and a switch back, that take `fetch` away from the pushed orders are refused

## 3. What no scenario drives — the fault tests first, then each piece of code with the inner test that needs it

- [x] 3.1 The fault-test harness, against a real Postgres, with a source whose answers the test holds back and lets go one at a time, so reads are forced to overlap; fault tests 1 to 18 of `design.md` written in it first, each marked expected to fail and naming the task that turns it green. Parts 207 and 208 add to it
- [x] 3.2 The migration (adds only) and the app user's grant on the sequence; the previous version's statements run on the upgraded database
- [x] 3.3 The rule that orders two copies, as plain values: newer, older, not sure; no database, no clock
- [x] 3.4 An asked ticket committed before each question, an answered one with each block
- [x] 3.5 One open read per slice and way; a task's read takes its lock at its start; clean-ups touch only their own way; leases written from the database's clock; a killed command's slice is freed once its lease has run out, and a command that lost its slice stops
- [x] 3.6 The seal: each copy and each "gone" compared by the rule; a record found unchanged that changed since; a record set aside is never taken as different; no delete inferred
- [x] 3.7 Tickets noted for every answer (unchanged, unusable, never held) of a pushed dataset, scheduled or not, and for no other; pages show no record that was never held
- [x] 3.8 Asking again: the trigger event stored in the seal, once per waiting key, its seal task added after, even when one waits already; an event seal's own "not sure" waits as a try, then is set aside with its reason, and makes no new question
- [x] 3.9 One open seal task of each kind per slice, every look-up of the next seal naming its kind; events fetched by the definition in force; the plan's coming back and the handing on of events taken out
- [x] 3.10 A switch, or a switch back, that takes `fetch` away from a pushed dataset refused, at the switch-on check and at recording, against the dataset's last definition
- [x] 3.11 The missing records and their fetches in a complete read; taken over by the next attempt from what is stored, a try spared only when more answers are stored than at its start, and a budget wait then counted as progress, as the list's end and any answer of the source, an error included, are; a batch one budget window can't pay for fails the read, naming the budget and `fetch-batch-size`; what has no answer after the last try kept, the rest sealed; a fresh sign-in for each fetch; the early stop, judged once 100 answers are stored; no answer set aside
- [x] 3.12 The host fetches for one slice of a table; the catalog says so; a package built earlier counts as having no fetch
- [x] 3.13 The in-memory engine, `MemorySource` and `fcon data read` in full delete by the same rule
- [x] 3.14 A comparison of a million unchanged records sealed: its time measured, noted in this file
  - Measured 27-Dec-2026 on a developer's Windows laptop, Postgres 18 in the shared Docker container, through
    `start_read`, `Read.add` and `Read.seal` (a script outside the suite): a dataset of 1,000,000 records loaded,
    then read again whole, every record unchanged, one slice.
  - Not pushed: the unchanged read's seal 2.2 s; record state untouched (202 rows updated in all, the versions'
    and slices' own); the tables grew 38.1 MB (the read's blocks).
  - Pushed: the same seal 100.3 s, of which marking the candidates 17.7 s and moving the tickets of every record
    up 43.6 s; 1,000,202 rows updated, one in place per record (decision 3's extra writing); the tables grew the
    same 38.1 MB, as the updates fit their pages.
  - So the extra writing costs about 98 s a million records a comparison, not the few seconds the design expected.
    Measuring it found a seal that timed out on a new dataset's first load of 20,000 records (the ticket update
    joined each record to every candidate); fixed by looking the candidates up by key.
  - Made cheaper the same day, no rule changed: a seal with no record found unchanged (a first load) moves no
    ticket up; marking the candidates and moving the tickets up are one statement, joined to record state by its
    own key; the candidates' temporary table is half-full, so marking stays a HOT update (record state already was:
    `fillfactor = 50`, `asked` and `answered` unindexed, every update HOT). Measured again on the same laptop:
    not pushed 2.6 s; pushed 111.3 s, of which the one statement 53.0 s (was 17.7 + 43.6 = 61.3 s), building the
    candidates in Python 19.0 s and copying them in 28.2 s (not timed before), their index 2.4 s. The laptop's
    timings vary by about 10% from run to run, so the total did not measurably improve: the copy of a million
    candidates is now the larger cost, and the next step if the owner wants it.
- [x] 3.15 `comparison-without-fetch` and `full-read-without-fetch` in the flow library, and the plan's lasting failure in the same words; `fcon data read` refused for a dataset a flow reads, at its start and at its seal
- [x] 3.16 Every fault test of 3.1 passes, none still marked expected to fail

## 4. Completion

- [x] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, the tests of the files touched
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md` (a record that kept changing, a switch refused for taking `fetch` away, records a read could not check, a comparison refused, an incomplete list), `docs/deploy.md` (stop the workers for this upgrade), the connector guide on `fetch`, `docs/requirements.md` § 7 (R3.2, R3.34, Q-19), and issue 202's item 2 marked done there
- [ ] 4.3 The security checklist and an adversarial review of the code (the owner, 26-Dec-2026): Codex if it is available, else a different Claude model; up to 5 rounds, another while the last found anything at level 1 or 2; each finding checked against the code and triaged (AGENTS.md § Review guidelines)
- [ ] 4.4 The new and changed scenarios pass, zero pending or undefined steps; the merge queue runs the full suite
- [ ] 4.5 The review videos recorded and copied to the demos folder for the owner
- [ ] 4.6 Archive the change as the branch's last commit, after the owner has watched the videos
