## 1. Acceptance steps: one task per group of pending steps; each fails for the right reason, then passes

- [x] 1.1 several-triggers: orders polled, pushed and compared, shown on the dataset's page; a comparison of a shop that can't list refused by the check
- [x] 1.2 several-triggers: order 1001 found by the webhook then the poll, once; a late webhook doesn't bring back an old status
- [x] 1.3 several-triggers: polls go on while the night's comparison reads; the comparison's schedule moved, cleared and switched off
- [x] 1.4 several-triggers: a pushed dataset's comparison lists once
- [x] 1.6 several-triggers: orders spread over two slices by their keys from one read; webhooks on orders split by shop refused (the split-out of 29-Dec-2026)
- [x] 1.5 record-sync: orders polled and pushed can be synced

## 2. The flow library

- [x] 2.1 `Compare(schedule=...)`; `pushes=` and `compare=` on a dataset, refused where the change is not a cursor or the source is a table
- [x] 2.2 The catalog item: `pushes`, `compare`, the comparison's code schedule, the dataset marked as taking events by key
- [x] 2.3 `fcon check`: a webhook whose source can't fetch, a comparison whose source can't list or fetch

## 3. The engine: each arrives with the inner test that needs it

- [x] 3.1 The migration: runs marked as comparisons; the scheduled-run key and the open-seal rule widened by it
- [x] 3.2 The whole slice: its name and bounds
- [x] 3.3 The inbox, the webhook receiver and sync by id take a polled dataset that takes events by key
- [x] 3.4 Reads note every answer's tickets on such a dataset
- [x] 3.5 The scheduler starts comparison runs from the dataset's schedule in force, apart from the poll's runs
- [x] 3.6 The plan reads once: a poll of a key-hash split through the whole slice; a comparison complete over every slice, a pushed dataset's too
- [x] 3.7 A complete read refused as empty only when all its slices together kept nothing
- [x] 3.8 Splits by a value, a day or a month refused for webhooks and comparisons, and their polls not built yet, as before; records moving between slices left for #250
- [x] 3.9 The comparison schedule setting refused on a dataset that declares no comparison

## 4. Where operators see it

- [x] 4.1 The dataset's page: its triggers and both schedules, with where each comes from (UI checklist on issue 207)
- [x] 4.2 A comparison run marked as such on the flow's runs

## 5. Completion

- [x] 5.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry, the migrations check
- [x] 5.2 The independent verifier against the UI checklist on issue 207, at 1280 px
- [x] 5.3 The code review, its findings triaged
- [x] 5.4 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7
- [ ] 5.5 The review videos of the new scenarios: put off by the owner (29-Dec-2026), recorded before the merge; they go to the Demos folder, not the repo
- [x] 5.6 The specs synced and the change archived
