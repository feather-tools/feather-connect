## Why

Today an operator sees what ran, and why it failed, only from the command line (`fcon runs`,
`fcon workers`) and the worker's own log. The owner wants a basic dashboard soon, to see how a
flow runs (issue 86, scope cut of 14-Dec-2026). This change gives every signed-in user five pages
that answer "what is running, what failed, and why", from the product's own stored data.

What people get: an overview with failed runs in the last 24 hours, workers alive of all, and
tasks waiting, a list of the runs that failed lately, and the waiting work by kind with the
deliveries on hold (R7.1, first cut); the runs, newest first, paged and filtered by flow and
state; a run with its tasks grouped plan, read, seal, deliver, a first-try plan as one line (R7.4);
a task with every attempt, the record keys it read or wrote, paged, and its own log (R7.4, Q3 A);
and a run's whole log in the order written, narrowed to warnings and errors on demand, paged
(R7.21). The log lines a package writes are kept in the database, masked as today (R7.15, Q1 A).
Each page has a Reload button; a button that calls the server cannot be pressed twice.

## What Changes

- **Task log lines are kept.** The worker writes the lines a task's package logs, masked, to the
  database in small batches, within the existing cap of 10,000 lines per task. Each line keeps its
  task, attempt, time, level and text, with the tenant and the stamps of convention 12.
- **Five pages behind sign-in**, in one shell with a plain sidebar (Overview, Runs) for every
  signed-in user: Overview `/`, Runs `/runs`, a run `/runs/<id>`, a task `/runs/<id>/tasks/<id>`,
  and a run's log `/runs/<id>/log`. Lists are paged by key, never by offset.
- **Only the user's tenant.** A run, task or line of another tenant answers "not found", even by
  its address. Any signed-in user may view these pages; no new right.
- **Reload by hand.** Each page's changing part (the overview's numbers, the runs table, a run's
  tasks, a task's attempts and log, the run's log) is its own template partial, so auto refresh
  through HTMX can come later without reshaping the pages. A button that calls the server is
  disabled and says it is busy until its first call returns.
- **Light theme only**, every colour a CSS variable, so #108's themes drop in without touching
  templates.

Not in this change (moved to #108 by the scope cut): the menu grouped and shown by role, greyed
items for what is not built yet, the light and dark theme switch. Not in M1's first cut of R7.1:
stale datasets, budget use and alerts (M1.1). Auto refresh comes soon after. Seeing the full data
a task read or delivered waits for masking (R7.6) and its own issue. Clearing old log lines is
#37's retention (R7.15).

How we will know it is broken: the pages log nothing new on success; a bug answers the error page
and one log line, as every page does today. A batch of log lines that cannot be written is logged
once per task under `fcon.hosting` as a warning, and the task goes on. No new measure or alert.

## Capabilities

### New Capabilities

- `run-monitoring`: the overview, the runs, a run, a task, and a run's whole log, as a signed-in
  user sees them, and the task log lines they show.

### Modified Capabilities

None.

## Impact

- `fcon_server.pages` and new modules beside it: the dashboard's views and routes; templates for
  the shell, the five pages and their partials; `static/fcon.css` gains the shell, tables and
  badges as CSS variables; one small static script for the busy buttons.
- A new table, `fcon.task_log_line`, added by a migration that only adds (convention 15), with
  ADR 0037 for writing its rows set-based without an audit record.
- `fcon_server.hosting.session.PackageLog` keeps the lines it logs; the worker writes them.
- Requirements R7.1 (partial), R7.4, R7.15, R7.21 in `docs/requirements.md` § 7.
