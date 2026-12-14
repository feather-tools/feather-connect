## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [x] 1.1 Page objects for the run actions and the Test button; steps for a protected environment, a worker hosting shop-flows (or none), a failed deliver task, a running run

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 run-monitoring "Run now queues a run started by hand"
- [x] 2.2 run-monitoring "A double click on Run now starts one run"
- [x] 2.3 run-monitoring "Cancelling a running run"
- [x] 2.4 run-monitoring "In a protected environment a cancel needs a reason"
- [x] 2.5 run-monitoring "Retrying a failed deliver task"
- [x] 2.6 run-monitoring "A retry of a task changed since it was read is refused"
- [x] 2.7 run-monitoring "A viewer sees no action and a viewer's cancel is refused"
- [x] 2.8 connections "The page's test with the right key says OK"
- [x] 2.9 connections "The page's test with a wrong key says why it failed"
- [x] 2.10 connections "With no worker hosting the package the page says so"
- [x] 2.11 connections "A double click on Test connection sends one test"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 `dashboard/actions.py` (decision 1): run now (slices too), cancel, retry; rights, reason, versions
- [x] 3.2 The routes and buttons (decision 2)
- [x] 3.3 The migration and the worker's claim of test requests (decision 3); convention 14 tables
- [x] 3.4 The connection page's Testing… state (decision 4)
- [x] 3.5 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7 (R8.1, R8.5, R8.6)
- [ ] 3.6 `openspec validate run-actions --type change --strict` before archive
