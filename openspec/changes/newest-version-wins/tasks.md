## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 The events project: the listing shop also fetches an order by its key; its list can be held part way and let go; a listing shop without `fetch`; the shop system counts each ask

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 events-and-readiness: a comparison is running and has read order 1001; the event's order reaches the warehouse meanwhile; the comparison is still running
- [ ] 2.2 events-and-readiness: the comparison ends; the warehouse still holds the newer copy, and was never sent the older one after it
- [ ] 2.3 events-and-readiness: an order made, and an order removed, during the comparison
- [ ] 2.4 events-and-readiness: the shop was asked twice, and no event waits
- [ ] 2.5 events-and-readiness: the check refuses a shop that can only list its orders
- [ ] 2.6 events-and-readiness: a record that keeps changing is set aside, saying so
- [ ] 2.7 events-and-readiness: a schedule set by the operator fails, and the events go on
- [ ] 2.8 stored-data: a read overtaken by another is refused
- [ ] 2.9 events-and-readiness: the two existing comparison scenarios pass with the shop that also fetches

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 The migration (adds only) and the app user's grant on the sequence; the previous version's statements run on the upgraded database
- [ ] 3.2 The rule that orders two reads, as plain values: newer, older, not sure, the same read; no database, no clock
- [ ] 3.3 A read draws its asked ticket before anything is asked, its answered ticket with each block; a parked read keeps its first
- [ ] 3.4 One open read per slice and way; a task's read takes its lock at its start; clean-ups touch only their own way
- [ ] 3.5 The seal: each copy, each delete said and each record not listed compared by the rule; a record found unchanged that changed since; a record set aside is never taken as different
- [ ] 3.6 Tickets noted on unchanged and never-held records while another read of the dataset is open, and not otherwise; pages show no record that was never held
- [ ] 3.7 Asking again: the trigger event stored in the seal, once per waiting key; an event seal's own "not sure" waits as a try, then set aside with its reason; the hub's own question doesn't restart a readiness quiet time
- [ ] 3.8 One open seal task of each kind per slice; the plan's coming back and the handing on of events taken out
- [ ] 3.9 A comparison of a million records sealed while an event seal is open: its time measured, noted in this file
- [ ] 3.10 `comparison-without-fetch` in the flow library, and the plan's lasting failure in the same words; a read outside a task refused when the dataset changed since
- [ ] 3.11 The fault tests of `design.md`, 1 to 10, in one harness the next pull requests add to

## 4. Completion

- [ ] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, the tests of the files touched
- [ ] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md` (a record that kept changing, a comparison refused), `docs/deploy.md` (replace the workers right after the upgrade), the connector guide on `fetch`, `docs/requirements.md` § 7 (R3.2, R3.35 in part)
- [ ] 4.3 The security checklist and the code review (AGENTS.md § Review guidelines), its findings triaged
- [ ] 4.4 The new and changed scenarios pass, zero pending or undefined steps; the merge queue runs the full suite
- [ ] 4.5 The review videos recorded and copied to the demos folder for the owner
- [ ] 4.6 Archive the change as the branch's last commit, after the owner has watched the videos
