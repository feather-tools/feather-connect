## Why

Most systems a flow reads from or writes to limit how often they may be called: so many calls a
second, a day. Today every task calls as fast as it likes, so two flows sharing one system can
use up its daily limit by noon, and an urgent read waits behind a backfill. This change (issue
46, R6.5, R6.12, R13.10, HC-07, HC-08, milestone M1) builds the call budgets agreed in issue 42,
point 7, with review round 1 fix 5, round 2's short lifetime for low-priority calls and round
3's budget service: named limits shared by every flow, route and worker, a reserved share for
urgent work, and a visible wait, never a failure, when a limit is reached.

What people get. A developer names a budget on a dataset or a route; every call the shared web
client makes for it counts. An operator sets, per environment, how many calls the budget allows a
second, a minute, an hour or a day, and the share kept for high-priority work. However many
workers run, the limit is never passed. Work that reaches it waits, shown as "waiting for budget
shop-api until 14:05", and carries on from where it stopped when the window frees: a read keeps
its place, a delivery sends nothing twice. Only work that could never finish, one call costing
more than a window allows, fails at once, naming the budget, instead of waiting for ever.

## What Changes

- **Budgets named in code** (point 7; design decision 1): a dataset already names one
  (`budget=`); a route gets the same. Every call through a budget counts; work with no budget
  named, or whose budget has no limits, is never held back.
- **Limits set by an operator** (point 7; decisions 2, 3): `fcon budgets set <name>` with calls
  per second, minute, hour and day and a reserved share, audited with its reason (needed in a
  protected environment, as for settings); raising or clearing a limit wakes the work waiting
  for it;
  `fcon budgets` lists each budget with what its windows have used; `fcon budgets clear`. A
  budget with no limits limits nothing. Windows are fixed and counted by the database's clock,
  in UTC.
- **Priority** (point 7, point 8; decision 4): a `call-priority` setting, high or normal, on flows and
  routes, given in the code's definitions or by an operator. High-priority work may use the
  whole limit; other work only the limit minus the reserved share.
- **Calls handed out in small blocks** (point 7, round 1 fix 5, rounds 2 and 3; decisions 5, 6):
  the worker takes a block of calls in one short transaction, checked against every window at
  once, when the package's code asks for more; a block ends with its shortest window, and a
  normal-priority block also after 10 seconds; what's left is given back to the same window.
- **A visible wait** (point 7, round 1, round 3; decisions 6, 8): a task that can't get calls
  waits for the budget until its window frees, spending no try; a delivery returns to waiting
  with it. The budget's waiters are woken together. The run's page shows which budget and until
  when.
- **Work that could never finish** (R6.12; decision 7, as the owner changed it on 23-Dec-2026):
  a single call too costly for the budget's smallest window fails at once, naming the budget. A
  read needing more calls than a window allows waits and resumes across windows.
- **A batch bigger than a window is cut to fit** (decision 9; the owner, 23-Dec-2026): a
  delivery's blocks, and an event seal's fetch, are cut to the calls the budget's smallest window
  allows at their priority, in order, so each part finishes in one window; the task's log says
  why, and each block's progress.
- ADR 0048: budget windows are counted without an audit record.

## Capabilities

### New Capabilities

- `call-budgets`: named call limits shared by every flow, route and worker, with a reserved share
  for high-priority work; reaching a limit is a visible wait that resumes where it stopped; work that could
  never finish fails at once.

### Modified Capabilities

None.

## How we will know it is broken

- **Logs** (on `fcon.budgets`, with the tenant, task and budget, never a secret or a call's
  address): each wait for a budget, with the window that is full and until when; each wake, with
  how many tasks it woke; each call refused as never fitting; each change to a budget's
  limits, by whom (also audited).
- **Measures:** `fcon budgets` shows each window's calls used now; the read and deliver log lines
  already count calls.
- **Alerts:** none yet; "a budget is nearly used up" is R11.2 (#127). The runbook gets an entry
  for work waiting on a budget and for work refused as never fitting.

## Impact

- Code: `fcon_server.budgets` (new: limits, windows, blocks, waits and wakes),
  `fcon_server.worker` and `fcon_server.hosting` (the host asks for calls; the task waits),
  `fcon_server.engine` (the task's budget and priority; the leader's tick wakes waiters),
  `fcon_server.catalog` (the `call-priority` setting), `fcon_server.api` (budget routes),
  `fcon_sdk` (`Route(budget=)`, the web client's calls),
  `fcon_cli` (`fcon budgets`), the run's page.
- Database: one expand-only migration: the budget and budget window tables, and the task's
  budget column.
- Docs: `adr/0048`, `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7.
- Not in this change: the budgets page (R7.7, M1.1); budget use on the overview (R7.1); changing
  a budget for a while (R8.7, M2); a record's cost and previews of budget use (R13.2's second
  half, R8.8); the `fcon check` budget warning (R1.5).
