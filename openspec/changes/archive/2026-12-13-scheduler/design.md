## Context

The contract is #42 (D-03), points 1 and 5 with its three review rounds, and #44's agreed design
with the owner's answers of 8-Dec-2026 (question 1: no connection hours, now #96; question 2: intervals from one minute up,
see Decision 3). Already built: runs keyed by flow and scheduled time, the overlap queue, a run's
skipped state with its reason, `cancel_run(by_overlap=True)`, day runs and the sweeper's jobs
(#43); workers that take a queued run from plan to deliveries (#45, #82); a flow's `on`,
`schedule`, `time-zone`, `paused-until`, `overlap` and `catch-up` settings (#34).

```mermaid
flowchart LR
    subgraph s1["fcon server A"]
        loop1["leader loop<br/>(own connection)"]
    end
    subgraph s2["fcon server B"]
        loop2["leader loop<br/>(own connection)"]
    end
    lock[("session lock<br/>+ fcon.scheduler_leader (term)")]
    loop1 -- "holds" --> lock
    loop2 -. "tries every 5 s" .-> lock
    loop1 -- "tick: one tx per start,<br/>term checked" --> runs[("fcon.run + plan task")]
    loop1 -- "every 30 s" --> sweeper["sweeper jobs (#43)"]
    runs --> workers["fcon worker (#45, #82)"]
```

## Goals / Non-Goals

**Goals:** a flow switched on with a schedule runs by itself; overlap, catch-up, pauses and
switched-off flows decide each start and every start is recorded; one leader at a time, which a
frozen old leader cannot contradict; the sweeper runs; shaped so #94 adds per-slice schedules.

**Non-Goals:** connection hours (#96); polls inside a day's run (question 2: #98); readiness firings
(#37); starting a run by hand from the dashboard (#87); budgets (#46); fault tests (#47).

## Decisions

### 1. The leader: a session lock, a term row, checked in every decision

`fcon server` starts a leader loop on a thread, with a connection of its own (not the pool's):
every 5 seconds a follower tries `pg_try_advisory_lock` on the leader lock (class 44). On getting
it, it raises the term in `fcon.scheduler_leader` (one row: `term`, `server`, `since`) and leads.
Every decision transaction first runs `SELECT ... FROM fcon.scheduler_leader WHERE term = %(term)s
FOR SHARE`; no row means another server has taken over, and the transaction ends without a write
(`LostLeadershipError`); the loop then drops the lock and follows again. The lock decides only who
may try to take over; the term decides who may write (#42 round 3). A leader whose lock connection
breaks stops leading at once.

`server` is the host name and process id, shown by `fcon workers` ("scheduling: <server> since
<time>") and its `--json` (`"scheduler": {"server", "since", "term"}`), the dashboard's "who
leads" until the dashboard shows it (#86). `build_app` takes `scheduler=False`; only `fcon server`
turns it on, so the app's tests start no thread.

- Rejected: the lock alone. A leader frozen past a network drop could wake and write after the
  new leader decided the same start differently; the term makes its writes fail.
- Rejected: a `fcon scheduler` process of its own. One more thing to deploy; every server already
  runs and the lock makes them take turns.

### 2. The leader row belongs to no tenant (ADR 0035)

Leadership is the product's, not a tenant's: the row has no `tenant_id`, like the upgrades'
bookkeeping. It is written only by the leader loop, through plain SQL beside the store's helpers,
with no audit record (the engine's own move, ADR 0030). ADR 0035 records this exception to
conventions 11 and 14.

### 3. Schedules: cron fields, or an interval of a minute or more

`fcon_server.engine.schedules` turns a schedule in force and a time zone into start times:
`starts_between(schedule, zone, after, until)` yields each start in `(after, until]`, oldest first.

- **Cron** (five fields: minute, hour, day of month, month, day of week; `*`, lists, ranges and
  steps; day of month and day of week combine as cron does, by "or" when both are restricted),
  matched against local wall-clock minutes. A local time that doesn't exist (clocks forward) runs
  at the first valid instant after the gap; a time that happens twice runs once, at its first
  occurrence (`fold=0`). Written here (about 80 lines) rather than a dependency: the rules are
  small and #42's daylight-saving rules are ours to pin.
- **Interval** `every <n><s|m|h|d>`, at least 1 minute, counted from midnight UTC on 1 January
  1970: `every 15m` starts at :00, :15, :30, :45; `every 1d` at midnight UTC. A time zone doesn't
  move an interval.
- `known_settings.Schedule` accepts both shapes and refuses an interval under a minute, saying
  intervals under a minute come later (question 2, answer A, with the owner's floor of one minute); the SDK checks a flow's
  `schedule` the same way when the package is checked. Polls in a day's run are #98.

### 4. A schedule entry, so #94 adds slices without rework

The tick works on **schedule entries**: `(tenant, flow, package version, settings in force)`, one
per flow today, read by one scan across tenants (`scheduled_flows`: flows in the code whose
`schedule` in force is set, with the code's settings under the operator's). Every step after the
scan (due starts, decisions, the run's key) takes an entry, not a flow. #94 gives an entry a slice
and its own schedule from the package table, adds the slice to the run and to its unique key, and
changes the scan; the timetable, the decisions and the leader stay as they are.

### 5. Where a flow's timetable resumes: its latest scheduled run

The scheduler keeps no cursor of its own. A flow's next starts are those after its latest run
`started_by = 'schedule'` (any state, skipped included), up to now. A flow with none yet starts
from one minute ago, so a start in the last minute runs and none before it is "missed". A changed
schedule resumes from the same point.

- Rejected: a cursor row per flow. A second record of what the runs already say (#42 point 1:
  the rows are the state).

### 6. One start, one transaction

For each entry, in time order of its due starts, the tick opens one transaction in the entry's
tenant (convention 11; the scan's row gives the tenant, ADR 0030), checks the term, and decides:

| In order | The start |
|---|---|
| flow `on` is off | skipped, "flow switched off" |
| `paused-until` after the start's time | skipped, "paused" |
| missed, `catch-up: none` | skipped, "missed while down" |
| missed, `catch-up: latest`, not the newest missed | skipped, "caught up as one run" |
| missed, `catch-up: each`, older than the newest 1,000 | skipped, "over the catch-up cap" (#42 round 1) |
| a run of the flow queued or running (not a day's run) | by `overlap`: `skip` → skipped, "previous run still going"; `queue` → queued, its plan task waiting for its predecessor; `cancel` → each such run cancelled by `cancel_run(by_overlap=True)`, then queued with its plan task; a hand-started or readiness run that can't be cancelled makes it queue |
| otherwise | queued, with its plan task |

`catch-up: each` queues its runs behind one another, whatever `overlap` says, so no missed start
is lost to `skip`. A run is added by `add_run` (`ON CONFLICT DO NOTHING` on the run key): a start
already made, by this leader or the one before, is left alone, and the transaction ends. The plan
task takes the flow's package version in the catalog. "Late" is more than one minute after the
start's time, by the application's clock (#42: the application's clock only for what a schedule
means in local time).

Pauses: a paused flow's starts are skipped while `paused-until` is after them, so the pause lifts
by itself at its end: the next start runs. A paused route's deliveries already come back at its
end (#36: the deliver task waits until then), so the leader wakes nothing.

### 7. The loop

The leader ticks every 5 seconds; it runs the sweeper's three jobs every 30 seconds. An entry
whose time zone or schedule can't be read (a time zone Postgres knows but Python doesn't, a schedule
stored before this change's check) is skipped with one log line per tick and does not stop the
others (#43's note on #44; #42 point 7: shown as failing, "recording why"). An error that is not
the store's stops the tick, is logged, and the loop goes on at the next tick.

### 8. Logs

`fcon.scheduler`: the term taken (server, term) and lost; each start made or skipped (tenant,
flow, scheduled time, state, reason); an entry skipped for a bad schedule. Never a token.

## Risks / Trade-offs

- A schedule or time-zone change near a start could make two runs for one real start (#42 round 1
  open point): accepted, the key is the start's instant.
- Clocks: a start is decided by the leader's clock; leaders on servers whose clocks differ by
  seconds could see "late" differently at a handover. Accepted: the run key still makes one run.
- A very long downtime with `catch-up: latest` writes one skipped row per missed start (a week of a
  start every minute is 10,080 rows). Accepted for M1.

## Migration Plan

`20261208T1200Z_scheduler_leader.sql` adds `fcon.scheduler_leader` with one row (term 0). Undoing:
a server of the previous version leaves the row alone and schedules nothing.

## Testing

Inner tests with a fixed clock and a real database: the timetable (cron, intervals, both daylight
saving changes in `Europe/London`), each row of Decision 6's table, a run key already taken, a
stale term writing nothing, a handover between two loops in one process, a bad time zone skipped.
Acceptance: the spec's scenarios on real servers and workers; scenarios on `* * * * *` wait up to
about a minute and a half each.
