## Context

The owner's answers on issue 87 (14-Dec-2026): retry as proposed; cancel with a reason only in a
protected environment; Run now on `/runs?flow=x`, a full read, no options; read again and Holds
left out; Test connection run by a worker (option a). Built already: the engine's `add_run` and
`add_task` (a run by hand, with its plan task, as the scheduler adds one), `cancel_run`,
`retry_task`; `api/runs.retry` and `api/environment.require_a_reason`; #105's
`run_connection_test` and `record_test`; #86's run pages and busy guard; the first change's
Connections pages.

```mermaid
flowchart LR
    page["run pages / connection page"] --> act["dashboard.actions<br/>run now, cancel, retry"]
    act --> engine["engine: add_run + plan task,<br/>cancel_run, retry_task"]
    page --> req[("connection_test_request")]
    worker["fcon worker"] -- "claim: SKIP LOCKED, lease" --> req
    worker --> test["run_connection_test (#105)"] --> last[("connection_test")]
```

## Goals / Non-Goals

**Goals:** the four actions on the pages, each with the operator's right, the version read where
there is one, a reason in a protected environment (run actions), an audit record, and one
request per press.

**Non-Goals:** read partitions again, Holds, options on Run now, the menu by role.

## Decisions

### 1. One service for the run actions

`fcon_server/dashboard/actions.py`: `run_now(store, caller, environment, flow)`,
`cancel(store, caller, environment, run_id, row_version)`, and the page's retry calls
`api.runs.retry` as `fcon retry` does. Each requires its right (`RETRY_TASKS` for retry and
cancel; run now and cancel use the same operator right as retry, unless `rights.py` has one of
its own), calls `require_a_reason`, then the engine in one short transaction. Run now adds the
run with `started_by = hand` and a fresh `start_key`, then its plan task for the flow's current
package version, as the scheduler does; a flow with a table of slices gets one run per slice,
as a scheduled start does. Engine refusals (`StateMoveError`) show their own text; a changed
version shows "changed by someone else" (409).

### 2. Buttons where the thing is

- Run now: on `/runs` only when narrowed to one flow; posts to `/runs/run-now` with the flow.
- Cancel run: on a queued or running run's page, not a day's run; posts the run's row version.
- Retry: on a failed task's page when a retry can requeue it; posts the task's row version.
- In a protected environment each form has a Reason field; elsewhere none.
- The view knows the user's role: a viewer gets no buttons. The routes still refuse (403).
- Success redirects (303, relative) to the run's page, or for Run now to the new run's page.

### 3. Test requests in a table of their own, claimed by a worker

`fcon.connection_test_request`: tenant, id, `connection`, `package_version` (one that uses the
connection and a live worker hosts), `state` (`queued`, `claimed`, `done`), `claim_token`,
`lease_ends_at`, with convention 12's stamps and row version; key `(tenant_id, id)`; a unique
partial index on `(tenant_id, connection) WHERE state <> 'done'`, written `ON CONFLICT DO NOTHING`,
so a connection has at most one open request (a second press finds it). The worker's loop, when
it has room, claims a queued request (or a claimed one whose lease, by `statement_timestamp()`,
ran out) for a package version it hosts, `FOR UPDATE SKIP LOCKED`, runs `run_connection_test`
with the request's creator as the actor (so the last test names who asked), marks it done. The
claim reads across tenants as the engine's claim does (convention 11, ADR 0030); the row found
gives the writes' tenant.

- Rejected: a task of a new kind in `fcon.task`. A task belongs to a flow and a run; a test does
  not, and the overview counts tasks.
- Rejected: running the test in the server process. The server has no package code (#105).

### 4. The page while a test is open

The connection's page shows "Testing…" in place of the button while a request is open, with a
`<meta http-equiv="refresh" content="2">` (no script, so the content policy allows it) until the
request is done; then the last test as usual. "A live worker" is one whose heartbeat is fresh by
the workers list's rule (#45) and whose hosted list names a package version that uses the
connection; with none, the page answers 409 with "no running worker hosts a package that uses
<connection>" and nothing is queued.

## Risks / Trade-offs

- A worker that dies mid-test: the lease runs out and another worker claims it again.
- Undo: the table only adds; removing the routes and the worker's claim removes the feature.
