## 1. Acceptance steps: one task per group of pending steps; each fails for the right reason, then passes

- [ ] 1.1 record-sync: order 1001 changed, unchanged, gone and deleted, never held, waiting on a failing source (the dashboard)
- [ ] 1.2 record-sync: 101 ids refused; a force push without a reason refused; a dataset that can't fetch by id refused
- [ ] 1.3 record-sync: force push to the warehouse only; held for approval; waiting on a paused route
- [ ] 1.4 record-sync: the command line and the API; a viewer refused and audited; earlier syncs listed; a sync sent again makes one

## 2. The engine: each arrives with the inner test that needs it

- [x] 2.1 `slice_of`, the one sorting function, used by the inbox, reading and the host
- [x] 2.2 The migration: sync requests and their routes, each event's sync and answer, forced deliveries
- [x] 2.3 Storing a sync: checks at the edge, the request audited, manual events in their slices, taken once
- [x] 2.4 The seal task raised to manual and started now; manual events claimed first in their slice
- [x] 2.5 Each event's answer, written when it is marked done
- [x] 2.6 Forced deliveries made in the seal; their records read when sent; the guard and the approval rules
- [x] 2.7 The answers of a sync: per id, its routes, what waits and why
- [x] 2.8 Fault tests: a sync against a comparison, a force push against a newer commit, a record the source fails on

## 3. Where operators use it

- [x] 3.1 The right to sync, for operators and administrators
- [x] 3.2 The "Sync by ID" tab, its form, recent syncs, and the answers page that reloads while ids wait
- [x] 3.3 The API: start a sync, read its answers
- [x] 3.4 `fcon datasets refresh`, waiting two minutes at most

## 4. Completion

- [ ] 4.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry, the migrations check
- [ ] 4.2 The independent verifier against the UI checklist on issue 208, at 1280 px
- [ ] 4.3 The code review (Codex), its findings triaged
- [ ] 4.4 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7
- [ ] 4.5 The review videos of the new scenarios
- [ ] 4.6 The specs synced and the change archived
