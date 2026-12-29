## 1. Acceptance

- [ ] 1.1 running-work: the last run is still going, so the start is skipped (the modified requirement's scenario, run by name; the race itself can't be timed end to end, so the inner test in 2.1 proves it)

## 2. The engine

- [ ] 2.1 A failing inner test: a scheduled start decided while Run now starts makes two runs whose plans both go
- [ ] 2.2 `begin_run`: locks the flow, reads its runs going, applies the overlap, adds the run; a day's run without the lock
- [ ] 2.3 The scheduler, Run now, readiness and the day's run go through it; their own going queries and locks removed

## 3. Completion

- [ ] 3.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [ ] 3.2 The code review, its findings triaged
- [ ] 3.3 Docs: `docs/requirements.md` § 7
- [ ] 3.4 The specs synced and the change archived
