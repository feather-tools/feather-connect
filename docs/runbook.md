# Runbook

What an operator looks at, and what to do, when something is wrong. Written for someone who did
not build the feature. A change that adds an alert adds its entry here (`change-modes`
§ Definition of Done).

## How to look

- **Is it running?** `/healthz` answers while the server process runs.
- **Is it ready?** `/readyz` answers `{"status": "ready", ...}` (200) when the server can also
  use the database; otherwise `{"status": "not ready", ...}` (503), and the host stops sending it
  traffic. It never says why, since anyone can ask: the cause is in the server's log.
- **The database's upgrades:** `fcon db status` lists the upgrades applied, with when they ran,
  and those waiting; it changes nothing. `fcon db upgrade` applies the waiting ones.
- **Logs:** one JSON object per line, each with the `tenant` and a `request_id`; follow one
  request by its id. A password, a session id or a form token never appears in a log line.

## Common situations

### The server is up but not ready

- **What it means:** `/readyz` answers `not ready`: the database can't be reached, or it waits
  for an upgrade.
- **First checks:** the server's log, which names the cause; `fcon db status`; the database's
  own health.
- **What to do:** start or reach the database; or run `fcon db upgrade`. The server becomes ready
  by itself once the database is.

### The record blocks are running out of days

- **What it means:** the server's log warns that the record blocks have partitions for fewer
  than 30 days after today. The stored data keeps each read's records in a table split by UTC
  day, and each upgrade makes the days from today through 90 ahead. When today's is missing,
  the server is not ready: no read can be stored.
- **First checks:** `fcon db status`; when the last upgrade ran.
- **What to do:** run `fcon db upgrade`, even with no upgrade waiting: it makes the missing
  days. The warning goes once the days are there.

### A person says they can't sign in

- **What it means:** usually a mistyped password, or repeated failures being slowed: after 3
  failures in 15 minutes for one name or from one address, each attempt waits, up to a minute.
  No account is ever locked.
- **First checks:** the audit records for that name (refused sign-ins, waits); whether the user is
  disabled (`fcon users list`).
- **What to do:** ask them to wait a minute and try once more. Resetting someone's password
  comes with the user-management pages; until then, a lost password needs a new user.

### The first administrator's password was lost

- **What to do:** on the host, `fcon users add <name> --admin` makes another administrator; the
  command asks for the password.

### An operator's value is for a name the code no longer has

- **What it means:** a new package version no longer declares a flow, dataset or route that an
  operator had set a value for. The value is kept, never dropped, and does nothing until a later
  version declares that name again. Recording the version printed a warning, and the server's
  log has a `fcon.catalog` warning naming it.
- **First checks:** `fcon settings list` shows every operator value, flagged "no longer in the
  code"; ask the package's developer whether the name was renamed without `renamed_from`.
- **What to do:** if the name was renamed, set the value again on the new name; then, or if the
  name is gone for good, `fcon settings clear <name> <setting> --reason "..."`.

### A connection test fails

- **What it means:** `fcon connections test <name> --package <folder>` signed in with the
  connection's stored values, and the outside system refused, or gave no answer within 60 s.
  The reason is kept with the connection, secrets masked.
- **First checks:** `fcon connections show <name>`: each setting's value in force and where it
  comes from, and whether each secret is set, by whom and when.
- **What to do:** correct the setting with `fcon connections set`, or replace the secret with
  `fcon connections set-secret <name> <secret> --reason "..."` (the value is read from the
  terminal or standard input), then test again.

### A connection's page says "Testing…" and never ends

- **What it means:** Test connection on the page queued a request, and no worker has run it: a
  worker hosting the package version the request names claims it when it has room, and runs it
  within about a minute. A worker that died mid-test leaves it claimed until its lease of two
  minutes runs out; another worker then claims it again.
- **First checks:** `fcon workers`: is a live worker hosting that package version, and is it
  busy with `FCON_WORKER_TASKS` tasks at once? The request itself:
  `SELECT connection, package, version, state, lease_ends_at, created_by FROM
  fcon.connection_test_request WHERE state <> 'done';`
- **What to do:** start a worker with that package's folder, or give a busy one room; look at
  the worker's log for `fcon.worker` warnings ("a test's claim failed", "given up"). Each test
  run leaves one line under `fcon.connections` with its outcome.

### A task fails because a secret has no value

- **What it means:** the task's connector needs a secret its connection has no value for on
  the server, or the worker could not open it: the worker's log has a `fcon.worker` warning
  naming the connection and the secret ("no FCON_ENCRYPTION_KEY", or sealed under another key).
- **What to do:** set the secret with `fcon connections set-secret`; give the worker the same
  `FCON_ENCRYPTION_KEY` as the server; after the key was changed, give the old one as
  `FCON_ENCRYPTION_KEY_PREVIOUS` until every secret was set again; after it was lost, set every
  secret again. Then retry the task.

### Work waits, and no worker runs it

Run `fcon workers` (with `docker compose -f deploy/compose.yaml exec worker` before it on one
machine). A worker shown as gone has been silent for 30 s: look at its logs, and restart it. A
version listed as one no worker hosts needs a worker started with that package's folder; until
packages are installed by the product, the setup's worker hosts none. A read that ends with "its
package crashed" counts against its task; at the third it fails: read the worker's log lines
naming the task (`package host … said:`) for the package's own output.

`fcon workers` also counts the work waiting by kind (`waiting: 1 plan, 0 read, 0 seal, 0
deliver`; `--json` gives it under `"waiting"`). What piles up says where to look:

- **plan or seal:** any worker runs them, whatever it hosts, so none is running or all are busy:
  start one, or raise `FCON_WORKER_TASKS`.
- **read or deliver:** only a worker hosting the version runs them; the versions no live worker
  hosts are listed below the count. Deliver tasks also wait, on purpose, behind an earlier
  delivery of their route and slice, while a route is paused, or while another sender holds the
  delivery (a minute, the pause, a lease): `fcon data deliveries <route>` says which.

### A task's log is missing lines on the dashboard

A task's page and its run's log show the lines its package logged, kept by the worker. A worker
that could not write them logs one `fcon.hosting` warning per task, "its log lines could not be
kept", and the task goes on: the lines are still in the worker's own log. Look at the database's
health (`fcon db status`). Past 10,000 lines a task's further lines are dropped, with one line
saying so.

### A flow doesn't run on its schedule

`fcon workers` names the server scheduling (`scheduling: <host>:<pid> since <time>`). "no
server schedules." means no `fcon server` holds the scheduler's lock: start one, or read the
servers' `fcon.scheduler` log lines (a term taken or lost, the database out of reach). Every
start is recorded: `fcon runs <flow>` shows a skipped run with its reason. "flow switched off"
and "paused": the flow's `on` and `paused-until` (`fcon settings`). "previous run still going":
the flow's `overlap` is `skip` and its last run hasn't ended. "caught up as one run" or "missed
while down": the servers were down, as `catch-up` says. A flow with no run at all and no
skipped one: look for "schedule cannot be read" in the leader's log (a time zone or schedule the
product doesn't know).

When the clocks go back, a local time that happens twice starts once, at its first occurrence
(#42): a schedule every minute or every hour has no starts during the repeated hour.

The scheduler's lock needs a session of its own: behind a connection pooler in transaction mode
several servers each think they hold it, and their ticks keep failing on a passed term ("term N
lost"). Point the servers at Postgres directly, or at a pooler in session mode.

### A deliver task failed

A deliver task fails with its delivery: a lasting error from the destination, the route's last
try, or a third crash of its package. The delivery's attempts say why.

- **First checks:** `fcon data deliveries <route>` shows the failed delivery and its attempts;
  `fcon runs` shows the run succeeded all the same (a delivery fails alone).
- **What to do:** once the cause is fixed, either `fcon retry <task id>` (the worker's log line
  `deliver task <id> of delivery <id>, route <name>, failed` names the task; it is queued again,
  and its worker moves the delivery back to waiting with fresh tries) or `fcon data retry
  <delivery id>` (the delivery moves to waiting and gets a new deliver task). Either is enough;
  the next section covers what stays stuck behind it meanwhile.

### A route is stuck behind a failed delivery

A route works each slice in order, so one failed delivery stops that slice on that route, and
only there (other routes and slices go on).

- **First checks:** `fcon data deliveries <route>` lists the slice's deliveries; the failed one
  shows its attempts, each with the error kind and message, and the ones behind it say which
  version they wait behind. `fcon data set-aside <route>` lists records refused one by one.
- **What to do:** if the cause is fixed (a password, a missing field at the destination),
  `fcon data retry <delivery id>`. If a newer version holds the slice's whole state, `fcon data
  supersede <delivery id> --by <newer id>` lets the newer one carry it. If the version should
  never go, `fcon data skip <delivery id> --reason "..."`; the skip is recorded with the reason.
  A delivery held for approval waits for `fcon holds approve` or `reject`.
- **When to escalate:** a delivery that fails again after a retry, with an error that names the
  product rather than the destination, goes to the developers with its attempts' output.

### A delivery fails because a looked-up state is gone

A route transform that looks up another dataset reads it as of the commit its delivery pinned
at its first lookup, so every retry sees the same state. A delivery keeps that state from
compaction until it ends; a replay copies the commit of the delivery it replays, whose state may
have been compacted away since. Its lookup then fails the delivery, never reading newer state.

- **First checks:** `fcon data deliveries <route>` shows the failed attempt, whose message says
  the base of the looked-up dataset as of a commit is expired and cannot be read as of the
  pinned commit.
- **What to do:** the state cannot come back, so retrying fails again. If a newer version of
  the slice carries what it should send, `fcon data supersede <delivery id> --by <newer id>`;
  otherwise `fcon data skip <delivery id> --reason "..."`.
- **When to escalate:** the same failure on a delivery that is not a replay: its pin should
  have kept the state, so it goes to the developers with the attempt's output.

### Events pile up in the inbox

Each pushed event is kept at once and sealed a few seconds later by its slice's seal task, on a
worker that hosts the package. Events that only name a record wait while their source can't be
fetched, and are tried again with a growing wait.

- **First checks:** the worker's log line for each seal names the slice, the events taken, the
  keys fetched, failed and set aside. `fcon workers` shows whether a worker hosts the package's
  version and how much work waits. Waiting events of a switched-off flow are expected: they wait
  until it is on again.
- **What to do:** start a worker hosting the version, or fix the source (its address, its
  secret). Events whose fetch failed past the dataset's `fetch-tries` are set aside as "fetch
  failed": `fcon data set-aside <route>` lists them. Raise `fetch-tries` or `fetch-time-limit`
  with `fcon settings` if the source is slow but healthy.
- **When to escalate:** events waiting while a hosting worker is alive and its log shows no seal,
  or seals that fail with an error naming the product.

### A period of a waiting flow stays waiting

A flow that waits for its data (`fc.Ready`) starts once per period and value of its split field,
when every dataset it names is read through the period, or delivered through it to a route.

- **First checks:** `fcon readiness <flow>` lists the periods with their state and what each
  waits for: a dataset not yet read through, a route not yet applied, "switched off", or the
  readiness interval. A dataset fed by events also waits for its quiet time and for its events
  still in the inbox.
- **What to do:** read the missing dataset, or fix the route the period waits for. A period that
  will get no more data (a shop closed for the day) is closed by hand:
  `fcon readiness close <flow> <period start> [--split <value>] --reason "..."`, audited.
- **When to escalate:** a period whose datasets were read after its end and still waits: send
  `fcon readiness <flow> --json` to the developers.

### Read data is kept past its keeping time

The leader empties a day of record blocks only when every version in it may expire: every route
has applied, skipped or superseded it, the dataset's `keep-records` has passed since, no hold or
set-aside record points to it, no pin or snapshot still reads it.

- **First checks:** the server's log names each version kept past its time because a route has
  not taken it, with the route. `fcon data deliveries <route>` shows what holds it back.
- **What to do:** unblock the route (see "A route is stuck behind a failed delivery"), decide the
  holds, retry or dismiss the set-aside records. The day is emptied at the next hourly run.
- **When to escalate:** a day kept with nothing named in the log, or a disk growing while every
  route is up to date.

## Alerts

None yet. Each alert a change adds gets an entry here: what it means, who is affected, first
checks, what to do, and when to escalate.
