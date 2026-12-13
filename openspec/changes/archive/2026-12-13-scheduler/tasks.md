## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [x] 1.1 Page objects and `support/engine_work.py` learn: a flow's schedule, switch and pause set through `fcon settings`; the flow's last scheduled start in the past (`past-start`, a skipped run written as an earlier leader would have); the list of runs with how each started and why it was skipped (`fcon runs`); a second server; the server scheduling, from `fcon workers`

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 running-work "A flow on a schedule runs by itself"
- [x] 2.2 running-work "A start is skipped, saying why" (switched off; paused)
- [x] 2.3 running-work "A pause with an end lifts by itself"
- [x] 2.4 running-work "The last run is still going, so the start is skipped"
- [x] 2.5 running-work "Three missed hourly starts are caught up as one run"
- [x] 2.6 running-work "Two servers make one run per start"
- [x] 2.7 running-work "Another server takes over"
- [x] 2.8 catalog-and-settings "A schedule every 30 seconds is refused"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 `engine.schedules` (decision 3): cron fields, lists, ranges, steps, day-of-month or day-of-week; intervals from the epoch; a time skipped by daylight saving runs after the gap, a repeated one once; `Schedule` setting and the SDK's check refuse other shapes and intervals under a minute
- [x] 3.2 The migration and the leader row (decision 2, ADR 0035); `scheduled_flows` across tenants (decision 4), the code's settings under the operator's
- [x] 3.3 The tick's decisions (decisions 5 and 6): each row of the table; where a timetable resumes; a start already made left alone; `each` queued behind one another; a hand-started run never cancelled
- [x] 3.4 The leader (decision 1): the lock and the term; a stale term writes nothing; a handover between two loops; the lock connection lost
- [x] 3.5 The loop (decision 7): ticks, the sweeper every 30 s, a bad time zone or schedule skipped and logged, other errors logged and the loop going on; `fcon server` starts it, `build_app` doesn't by default
- [x] 3.6 `fcon workers` and `--json`: the server scheduling and since when; `fcon runs` shows a skipped run's reason
- [x] 3.7 Logs (decision 8), tested: the term, each start made or skipped, never a token
- [x] 3.8 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7 rows of #44 (convention 18)
- [x] 3.9 `openspec validate scheduler --type change --strict` before archive
