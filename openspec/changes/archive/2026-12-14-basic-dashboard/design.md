## Context

The agreed design is issue 86's "Agreed design" comment (owner, 7-Dec-2026), cut by the owner on
14-Dec-2026 to a basic dashboard: the five pages, Q1 to Q3, the tenant rule, Reload with each
changing part its own partial, no double submit, light theme only with every colour a CSS
variable, one plain sidebar. Already built: the signed-in shell's first frame (the overview's
header, the gate, the form token), the engine's runs, tasks and attempts (#43, #82), workers and
their heartbeats (#45), stored record blocks (#35), the delivery ledger and its answers (#36),
and `PackageLog`, which logs a package's lines masked, up to 10,000 per task (#76).

```mermaid
flowchart LR
    browser["browser"] --> routes["fcon_server.pages<br/>dashboard routes"]
    routes --> views["fcon_server.dashboard<br/>views: what each page shows"]
    views --> store[("runs, tasks, attempts,<br/>workers, holds,<br/>record blocks, answers,<br/>task_log_line")]
    worker["fcon worker"] --> host["package host"]
    host -- "log frames" --> plog["PackageLog<br/>(masks, caps, batches)"]
    plog --> store
```

## Goals / Non-Goals

**Goals:** five read-only pages, each answering from the store within the user's tenant, paged
by key; the package's log lines kept and shown; Reload by hand; no double submit.

**Non-Goals:** the menu by role and the themes (#108); auto refresh (soon after); record values
(Q3, later with masking); retention of log lines (#37); the action buttons (#87).

## Decisions

### 1. Log lines in one table, written set-based by the worker, without an audit record

`fcon.task_log_line` holds one row per line a task's package logged: the task, its run (none for
a deliver task outside a run), the attempt (its number, as the engine numbers it), when it was
logged, the level, the logger and the text, already masked, with the tenant and convention 12's
created stamps. Rows are only added. `PackageLog` keeps the lines it logs, masked as today and
within the same cap, and the worker writes them in batches of up to 100 lines through
`tx.copy_rows` and `tx.stamp()`, in a short transaction of their own, with no audit record (ADR
0037: an audit record per log line would double every line). The 100th line, the
task's end and a lost lease each flush the batch; a batch that cannot be written is logged once
as a warning and the task goes on, as a log must never fail the work.

- Rejected: reading lines back from the worker's own log output. It lives outside the database,
  is per machine, and R7.15 asks for the product's own stored data.
- Rejected: writing each line in the transaction of the block it came with. A deliver task's
  lines come between blocks, and a read's lines would wait for the next block.

### 2. Lines are ordered by their time, then their id; every list pages by key

A line's order is `(logged_at, id)`: the worker's clock time, then the line's UUIDv7, which
orders the lines one worker writes in the same millisecond. The run's log, a task's log and the
runs list each page with "older" (or "next") links carrying the last row's key, never an offset
(convention 14). The runs list orders by `(created_at, id)` descending, and gains the index
`(tenant_id, created_at, id)`; the log by `(tenant_id, run_id, logged_at, id)` and
`(tenant_id, task_id, logged_at, id)`. A page holds 25 runs, 50 keys or 100 log lines.

- Rejected: a per-run sequence number. Lines of one run come from several workers at once; a
  shared counter would be a hot row.

### 3. A task's record keys are read from the blocks already stored, a block at a time

No new table: a read task's keys are those of the record blocks of the versions it read (their
`read_id` is the task's id), and a deliver task's are those of its delivery's answer blocks. The
page decodes only the key column of one block at a time, and its "next" link carries the block
and the row to start from. Values are never decoded or shown (Q3 A).

- Rejected: a key table written by every read and delivery. It would double the writes of every
  record for a page that is opened rarely.

### 4. What a page shows is computed in `fcon_server.dashboard`, separate from the routes

Each page has a view function returning a frozen dataclass the template only prints, and the
queries behind it live in `fcon_server.dashboard` (one module per page), apart from the HTML
routes in `fcon_server.pages`, so a JSON route can call them later (AGENTS.md § Front end). Each
page's changing part is its own template partial (`_runs_table.html`, `_run_tasks.html`,
`_task_attempts.html`, `_log_lines.html`, `_overview_numbers.html`), included by the page.

### 5. Times shown are the run's own stamps

A run has no start or end column. "Started" is the run's `created_at`; "took" is `updated_at`
minus `created_at` for a run that ended, and the time since `created_at` while it runs. The code
version is its plan task's package version. An attempt shows its own `started_at` and `ended_at`.

- Rejected: adding start and end columns to `fcon.run`. Every engine move would have to set them;
  the stamps already say it to the second.

### 6. The busy button is one static script; the content policy allows the site's own scripts

`static/fcon.js`, loaded in the page's head without `defer` (so a press on a page that has only
just arrived is held back too: the button does not exist before the script has run), disables a button whose form is sent and sets its text to
"Loading…" until the page answers; with scripts off the Reload button is a plain link-like `GET`
form. The content policy gains `script-src 'self'`, which still refuses inline scripts
(convention 4) and which HTMX will need.

- Rejected: no script, relying on the server. A `GET` cannot carry a one-time token, and the
  agreed design asks for the button to show it is busy.

### 7. Another tenant's row is "not found"

Every query names `tenant_id` from the request's context (convention 11). A run, task or page
of another tenant, an id that is not a UUID, or a task that is not of the run in the address
answers the not-found page. Any signed-in user may see these pages (`Action.SEE_RUNS`, held by
every role).

## Threats

The pages read data and take only ids, flow names, states and paging keys from the address.

- **Another tenant's data**: every query is filtered by the context's tenant; the scenario
  "Another tenant's run is not found" and inner tests check each page.
- **Secrets in log lines**: lines are masked by `PackageLog` with the task's secrets before they
  are kept; the store never sees an unmasked line. A secret a package hides from the redactor
  (split, encoded) is not caught, as in the worker's log today.
- **Script injection through log text, keys or flow names**: templates escape everything;
  `script-src 'self'` refuses inline scripts.
- **Bad paging keys**: a key that does not parse answers the first page; queries take it only as
  a bound parameter.
- **Load**: every list is paged and bounded; a log page reads at most 101 rows by index.

Checklist (security-baseline): access control per request (the gate, `SEE_RUNS`); tenant from the
context only; no secret in a log, page or audit record; output escaped; input parsed and bounded;
no new dependency.

## Risks / Trade-offs

- A log line's order across two workers is their clocks' order: lines of two tasks written in the
  same instant may interleave differently from wall time. Acceptable for an operator's log.
- Lines over the 10,000 cap are dropped as today, with one line saying so, which is kept too.

## Migration Plan

One migration that only adds: the table `fcon.task_log_line` with its indexes, and the index
`run_created_at` on `fcon.run`. The previous version runs on the new schema, ignoring them. To
undo, deploy the previous version; the table stays until a later contract step.
