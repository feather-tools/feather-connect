## Why

The dashboard (#86) shows what ran and what failed, and the Connections pages (first change of
#87) let an operator set a connection's values. But to act, an operator still needs the command
line: retry a failed task, cancel a run, start a run by hand, test a connection. Issue 87 asks
for these on the pages, and the owner answered how on 14-Dec-2026 (questions 1 to 6).

What people get: Run now on the Runs page of one flow; Cancel run on a queued or running run's
page; Retry on a failed task that a retry can requeue; Test connection on a connection's page,
run by a worker hosting a package that uses the connection, with the outcome shown when it ends.

## What Changes

- **Run now** (R8.1): on `/runs?flow=<flow>`, a button that starts a run by hand of that flow, a
  full read with the settings in force, no options. It is the engine's run by hand (`add_run`,
  `started_by = hand`, with its plan task), audited.
- **Cancel run** (R8.1): on a queued or running run's page (never a day's run), at the row
  version the page read; "changed by someone else" otherwise.
- **Retry** (#57's `fcon retry` service): on a failed task's page, for a failed deliver task or
  a failed seal task of a day's run still open, at the version read.
- Run now, Cancel and Retry ask for a reason only in a protected environment (`FCON_PROTECTED`),
  as the API does. Each needs the operator's right; a viewer sees no button and a post is
  refused.
- **Test connection on the page** (R8.5, the owner's answer 6 (a)): the page queues a test
  request; a worker hosting a package version that uses the connection claims it, runs the
  connector's test (#105's `run_connection_test`), and records the outcome as the connection's
  last test. The page shows "Testing…" and refreshes itself until the outcome comes. With no
  live worker hosting such a package, the page says so at once and queues nothing. One open
  request per connection: a second press while one is open sends no second test.

Not in this change: read partitions again (backfill, M1.1, R5.4); Approvals → Holds (#111); the
menu by role and dark theme (#108).

How we will know it is broken: each action writes its audit record; the worker logs one line per
test request it runs, under `fcon.connections`, as `fcon connections test` does, and a request
whose lease ran out is claimed again by the next worker. No new alert.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `run-monitoring`: Run now, Cancel run and Retry on the run pages.
- `connections`: Test connection on a connection's page, run by a worker.

## Impact

- `fcon_server/run_pages.py` and `run_views.py`: three POST routes and their buttons; a small
  `dashboard/actions.py` service beside `api/runs.py`'s retry.
- A new table `fcon.connection_test_request` (a migration that only adds), the worker's claim of
  it, the Test button and the "Testing…" state on the connection's page.
- `docs/requirements.md` § 7: R8.1, R8.5, R8.6; `docs/runbook.md` for a test request no worker
  claims.
