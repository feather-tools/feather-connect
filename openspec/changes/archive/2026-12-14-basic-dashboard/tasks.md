## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [x] 1.1 Engine work for the scenarios (`support/engine_work.py`): runs of a flow in a state at a time, tasks with attempts, a read's stored records, log lines through the product's `PackageLog` (masked with a given secret), a live worker, waiting tasks, a run in another tenant; page objects for the overview, the runs, a run, a task and a run's log

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 run-monitoring "The overview counts one failed run, one worker and the waiting work"
- [x] 2.2 run-monitoring "A run that failed lately opens from the overview"
- [x] 2.3 run-monitoring "Older runs come a page at a time"
- [x] 2.4 run-monitoring "The runs narrow to one flow's failed runs"
- [x] 2.5 run-monitoring "A retried read keeps its row with why"
- [x] 2.6 run-monitoring "A task shows both attempts and its error"
- [x] 2.7 run-monitoring "A task's record keys come a page at a time"
- [x] 2.8 run-monitoring "A task shows the lines its code logged"
- [x] 2.9 run-monitoring "The whole log names each line's task"
- [x] 2.10 run-monitoring "Only warnings and errors"
- [x] 2.11 run-monitoring "A long log opens quickly"
- [x] 2.12 run-monitoring "An API key in a log line is masked"
- [x] 2.13 run-monitoring "Another tenant's run is not found"
- [x] 2.14 run-monitoring "Reload shows a run's new state"
- [x] 2.15 run-monitoring "A double click sends one request"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The migration (decisions 1, 2): `fcon.task_log_line`, tenant-first key and indexes, and the runs' paging index; ADR 0037
- [x] 3.2 Keeping log lines (decision 1): `PackageLog` keeps masked lines within the cap, batches of 100 written set-based, flushed at the end; a failed write logged once and the task goes on; reads and deliveries pass their store
- [x] 3.3 The views (decisions 2, 3, 4, 5, 7): overview numbers, runs paged and filtered, a run's tasks grouped, a task's attempts, keys from blocks and answers, a task's and a run's log paged and filtered, the tenant filter and not-found answers
- [x] 3.4 The shell and pages: sidebar, partials, Reload, the busy script, `script-src 'self'`, CSS variables
- [x] 3.5 Docs: `docs/architecture.md`, `docs/runbook.md` (the batch warning), `docs/requirements.md` § 7 rows of #86 (convention 18), AGENTS.md convention 14's exception
- [x] 3.6 `openspec validate basic-dashboard --type change --strict` before archive (valid; strict mode warns only that fenced Gherkin scenarios lack the bold WHEN/THEN lines, as every spec here does)
