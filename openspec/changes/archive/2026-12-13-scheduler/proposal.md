## Why

Runs still need a person, or a test helper, to start them: nothing reads a flow's `schedule`.
This change (issue 44, engine build b of #42) adds the scheduler. One server at a time leads it;
the leader starts each flow's runs on its timetable, records every start it does not run with the
reason, catches up after downtime as the flow says, and runs the sweeper's jobs (#43) now and then.

What people get: a flow switched on with a schedule runs by itself (R5.1), in its time zone across
daylight saving; a start while the last run is still going queues, is skipped or cancels the
earlier run, as the flow says (R5.8); missed starts after downtime are caught up as one run, one
by one or not at all (R5.9); a paused flow's starts are recorded as skipped, and a pause with an
end lifts by itself (R5.5, R5.12, R6.4); with several servers exactly one schedules (R5.11).

## What Changes

- **A leader among the servers.** Each `fcon server` tries a Postgres session lock on a connection
  of its own; the holder raises a term number in a leader row and leads. Every scheduling decision
  checks, in its own transaction, that the term is still its own, so a frozen old leader changes
  nothing (#42 point 5, round 3). If the leader dies, its connection drops and another server
  takes over within seconds. `fcon workers` says which server leads and since when.
- **Schedules.** A flow's `schedule` in force is five cron fields, or a fixed interval of five
  minutes or more (`every 1m`, `every 2h`), read in the flow's `time-zone`. A local time that
  doesn't exist runs at the next valid time; one that happens twice runs once.
- **One run per start.** Each start inserts a run keyed by flow and scheduled time (the key #43
  built), with its plan task, so a start is never made twice, even during a handover. A start is
  recorded as skipped, with no tasks, when the flow is switched off ("flow switched off"), paused
  ("paused"), or overlapping with `overlap: skip` ("previous run still going").
- **Overlap.** `queue`: the new run waits behind the running one (#43's queue). `skip`: recorded
  as skipped. `cancel`: the running run is cancelled (its tasks stop at their next safe point) and
  the new one starts. A run started by hand or by readiness is never cancelled: the new run queues.
- **Catch-up.** A start the leader sees more than a minute late is missed. `latest`: the newest
  missed start runs, the others are skipped "caught up as one run". `each`: each runs, queued one
  behind the other, up to 1,000. `none`: missed starts are skipped "missed while down".
- **The sweeper's jobs run on the leader**, every 30 seconds.
- **Schedules checked when set.** A `schedule` that is neither shape, or an interval under five
  minutes, is refused when the operator sets it or a package declares it; a time zone Postgres
  doesn't know is skipped with a log line, and the other flows go on (#43's note on #44).

Not in this change (the owner's answers on #44, 8-Dec-2026): connection hours (#96); polls more
often than every minute inside a day's run (question 2: #98). Readiness firings are #37; a run
started by hand from the dashboard is #87. Per-slice schedules are #94: the timetable is computed
per *schedule entry* (a flow today), so #94 adds a slice to the entry and to the run's key.

How we will know it is broken: one log line under `fcon.scheduler` per term taken or lost, and per
start made or skipped (tenant, flow, scheduled time, reason), never a token; `fcon workers` shows
no leader, or a leader whose term is old.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `running-work`: flows start on their schedule; overlap, catch-up and pauses decide each start;
  one server schedules.
- `catalog-and-settings`: a schedule can be a fixed interval; an unsupported schedule is refused.

## Impact

- Code: new `fcon_server.engine.schedules` (cron and intervals in local time),
  `fcon_server.engine.scheduler` (one tick: due starts, decisions, runs), `fcon_server.engine.leader`
  (the lock, the term, the loop); `fcon_server.store.across_tenants` (the scan of scheduled flows);
  `fcon_server.catalog.known_settings` (`Schedule`); `fcon_sdk` (a flow's `schedule` checked);
  `fcon-cli`'s `fcon server` (starts the loop) and `fcon workers` (the leader).
- Data: one migration that only adds the leader row (`fcon.scheduler_leader`); a skipped run's
  reason is the run's existing `skip_reason`. ADR 0035: the leader row belongs to no tenant.
- Tests: inner tests with a fixed clock (timetables, daylight saving, overlap, catch-up, a stale
  term); acceptance scenarios on a schedule of every minute, with one and with two servers.
- Docs: `docs/architecture.md`, `docs/runbook.md` (who leads; a start skipped), `docs/requirements.md` § 7.
- Undoing it: the migration only adds; a server of the previous version doesn't schedule.
