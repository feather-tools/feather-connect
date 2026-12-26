## 1. Acceptance steps — one task per group of pending steps; each fails for the right reason, then passes

- [x] 1.1 postgres-connector: order 1002 read by its key; its row gone
- [x] 1.2 running-work: the event passes a waiting comparison, which still ends
- [x] 1.3 call-budgets: the event's read uses the kept share

## 2. Fetch by key — each arrives with the inner test that needs it

- [x] 2.1 The connector kit's check of a source's fetch
- [x] 2.2 Postgres `fetch`: rows, missing keys, batches, a query's rows, the values a poll gives
- [x] 2.3 Keys a column can't hold or spells otherwise; an error is never "not there"
- [x] 2.4 The catalog says the Postgres streams fetch

## 3. What runs first

- [x] 3.1 The migration; a task's trigger, set for events and comparisons
- [x] 3.2 The claim: the order, the kept place, the turns, fairness between flows as before
- [x] 3.3 A worker's kept place
- [x] 3.4 A delivery's trigger, lent to those in front of it
- [x] 3.5 The budget's kept share, both ways; waiters woken when there is room for their kind

## 4. Completion

- [x] 4.1 The checks for the files touched: ruff, pyright strict, vulture, deptry; the full suite runs in the merge queue
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/deploy.md`, the connector's README
- [ ] 4.3 The code review, its findings triaged
- [ ] 4.4 The review videos of the new scenarios
- [ ] 4.5 `docs/requirements.md` § 7 and the change archived, after the owner's OK
