# Architecture

The whole system on one page, for a developer new to it. Any change that adds or removes a
service, a store or an outside system updates this page (`change-modes` § Definition of Done).
The diagrams follow the `c4-diagrams` skill. The reasons for each choice are in [`adr/`](../adr/).

## Context: who and what it talks to

```mermaid
flowchart LR
  dev["Developer: writes flows in Python"] --> fc["Feather Connect"]
  op["Operator: runs, monitors and repairs flows"] --> fc
  agent["AI agent: the same, through the same rights"] --> fc
  fc --> src["Sources: the systems flows read from"]
  fc --> dst["Destinations: the systems flows deliver to"]
```

Sources and destinations are reached through connector packages. The first built in is the
Postgres connector (`packages/connectors/fcon-connector-postgres`, #121): it reads tables and
queries of a Postgres database outside Feather Connect, with the read side's user, and writes
rows with the write side's, keeping a record of its changes, `fcon_change`, in that database so a
delivery can be reversed (ADR 0042). That database is the operator's, never the product's.

The connector for DuckDB and MotherDuck (`packages/connectors/fcon-connector-duckdb`, #213) does the
same for tables kept for reports and analysis: in a DuckDB file on the worker's machine, which the
host running the flow opens only while it writes a block or takes a read's rows out (ADR 0058), or in
a MotherDuck database, reached over https with an access token. The file is the operator's too.

The HTTP connector (`packages/connectors/fcon-connector-http`, #210) reads and writes the records
of any system that answers JSON over a web API, with no connector written for it. The flow
describes the API: the path, where the records are and their key, how pages follow, how to ask for
what changed, the path of one record, and how a write sent twice does no harm. The operator gives
each side's address and chooses how it signs in (ADR 0057). A record missing from a list is kept:
the hub deletes one only by the mark the flow names, or when an event names it and the API answers
its own path with "not found", which counts only while that path finds another record. Asking the API about a missing record waits for #206.

Every call to these web APIs leaves the package host, through the kit's web client
(`ctx.http.signed_in`), which sends what the side signs in with only to the side's own address,
over https. An OAuth2 sign-in itself is the worker's: it calls the token address and gives the host
only the access token (ADR 0044). An API key, or a user and password, has no such step: the worker
opens it and gives it to the host for the web client to send, apart from the settings and secrets
the package's code reads.

## Containers: what runs, and where data lives

```mermaid
flowchart LR
  browser["Browser"] --> proxy["Caddy: https and certificates (production)"]
  proxy --> server["fcon server: FastAPI and Jinja2 under Uvicorn"]
  cli["fcon command line: users, tokens, db upgrade and status, the catalog and settings, data"] --> db
  remote["fcon server commands on any machine: status, runs, retry, check --env"] -- "https, token" --> proxy
  server --> db[("Postgres 18: schema fcon")]
  migrate["fcon db upgrade: one-shot, before the server starts"] --> db
  worker["fcon worker: runs the flows"] --> db
```

| Container | What it does | Talks to |
|---|---|---|
| `fcon server` | The dashboard: signed-in pages rendered on the server, `/healthz` and `/readyz`; the JSON API under `/api/v1/`, answered to an API token only (ADR 0032, `docs/server-commands.md`) | Postgres |
| `fcon` command line | Adding and managing users and API tokens, upgrading the database, recording the catalog, operator settings, connections and the connector packages in use (`fcon connections`, `fcon connectors`), starting the server; for a developer, reading a file into a dataset and following its records (`fcon data`); and the project commands, offline (`fcon new`, `check`, `test`, `build`; `docs/project-commands.md`), with `fcon dev`, which tries a flow on a hub on the developer's own machine through that hub's API; the server commands from any machine (`fcon status`, `runs`, `retry`, `check --env`; `docs/server-commands.md`) | Postgres; the project commands reach no database, they run the flow library, pytest and `uv build`; the server commands reach only an environment's API, with its token |
| `fcon db upgrade` | Applies the database's waiting upgrades, under a lock, before the server starts | Postgres |
| Postgres 18 | Every table in the schema `fcon`, each keyed by tenant | — |
| Caddy | In production only: https with automatic certificates, in front of the server | `fcon server` |
| `fcon worker` | Runs flows: plans and seals runs, reads from sources, delivers to destinations; signs in to systems that use OAuth2 and shares their tokens (ADR 0044) | Postgres, sources, destinations, those systems' token addresses |

One container image, `fcon`, runs every role; the command decides which (`docs/deploy.md`).

### Releases

The owner's tag `vX.Y.Z` releases everything at that one version (ADR 0062). `publish.yml` builds the
image for each processor, tests it, signs it, and publishes the release with the packages' wheels and
the one-machine setup, whose `compose.yaml` names the image by its digest. `pages.yml` then rebuilds the
GitHub Pages site: the documentation, and the package index, made from the wheels of every release. The
steps' logic is in `scripts/release.py`, which knows nothing of GitHub. A merge to `main` rebuilds the site too.

| Where | What | Who reads it |
|---|---|---|
| `ghcr.io/feather-tools/fcon` | The image, its signature and its contents list | Operators' machines |
| The repository's GitHub releases | Notes, wheels, the setup file; the record the index is made from | Operators; `pages.yml` |
| `https://feather-tools.github.io/feather-connect/` | The documentation of `main`, made by `scripts/docs_site.py` (ADR 0069) | Everyone |
| `https://feather-tools.github.io/feather-connect/simple/` | The package index | uv in a developer's project; a server's registry |

## Stored data

A read of a dataset's slice (a *partition*) is kept as a *version* of it, open until it is
sealed in one transaction (ADRs 0020 to 0024). Everything lives in Postgres:

```mermaid
flowchart LR
  read["A read: records in blocks"] -->|each block, with its read cursor| block[("record_block: zstd Parquet, split by day")]
  read -->|open version = the read lock| version[("version")]
  seal["Sealing: one transaction"] -->|only what changed| state[("record_state: one row per dataset and key")]
  seal -->|number, counts| version
  seal -->|commit number, last| progress[("dataset_progress")]
  snapshot["The snapshot, as of commit N"] --> base[("snapshot_base and snapshot_block")]
  snapshot --> block
```

- **Partitions** hold a slice's typed values, its start and end in UTC, and its business name's
  labels. **Versions** hold kind, state, counts, read cursor and position; their records are in
  **record blocks**, one zstd Parquet file per block, in a table with one partition per day so old
  days are dropped whole (made 90 days ahead by `fcon db upgrade`).
- **Record state** is one row per dataset and key: fingerprint, current slice, last-changed
  version, present or removed, and the tickets of the answer that last settled it. Sealing
  compares each read with it and writes only what changed and is newer (below, "Two reads of one
  slice").
- **Commit numbers** rise per dataset, given last in sealing, so "as of N" is exact. The
  **snapshot** of a partition is a base as of N plus the later versions; compaction swaps a new
  base in whole.
- The code is `fcon_server.data`, above the store. The rules it shares with the flow library's
  in-memory engine (fingerprints, a record's slice, its key) are the shared core's, `fcon_sdk.core`
  (ADR 0025).

## The engine: runs and tasks

Every piece of work (planning a run, reading a partition, sealing it, delivering a version) is a
task in Postgres, claimed with a lease, so a worker that dies loses nothing (ADR 0028). Three
tables, written only by `fcon_server.engine`:

- **`fcon.run`**: one per start of a flow (a schedule's time, a day, a readiness firing, a run by
  hand, a backfill), each kept once by its own unique key. Queued, running, then succeeded,
  failed or cancelled; or skipped with its reason. A day's run is created running and closes
  after its day ends in the flow's time zone.
- **`fcon.task`**: the four kinds (plan, read, seal, deliver) in one table. Queued with a "not
  before", claimed with a token and a lease, waiting with its reason, or done, failed or
  cancelled. Unique indexes keep one open task per delivery and one open seal task of each kind
  (a run's, an event seal's) per partition.
  A seal task is claimable only once every read of its run has ended.
- **`fcon.task_attempt`**: one row per claim that ends with an outcome, appended only.

A claim picks the next task across tenants, fairly between flows, with `FOR UPDATE SKIP LOCKED`;
every later write runs in the claimed task's tenant and is fenced by the claim's token, in the
caller's transaction, so a task's effect and its end commit together. Leases and every expiry
are the database's clock (ADR 0029). The engine's own moves write no audit record; an operator's
cancel or retry does (ADR 0030). A run ends in the transaction that ends its last plan, read or
seal task, its row locked first. The sweeper reclaims expired leases (failing a task at three
claims with no recorded end), catches missed wakes and closes ended days; the scheduler's leader
runs it every 30 seconds.

Of one flow's waiting work, the claim takes what started it in this order (`fcon.task.trigger`, ADR
0056): `manual` (a sync by id or a force push, once issue 208 builds them), `event`, `poll`,
`comparison`. The first two are urgent: scheduled work takes at most all but one of a flow's places,
and all but one of a worker's. Once a minute, for each trigger, a task that has waited that long
goes ahead of the order if none of its trigger was claimed meanwhile, so nothing is shut out.
A deliver task has the trigger of the read behind it, and lends an urgent one to the deliveries in
front of it.

**The scheduler** (#44, ADR 0035) runs in every `fcon server`; one leads at a time. Each tries a
Postgres session lock on a connection of its own every 5 seconds; the holder raises the term in
`fcon.scheduler_leader` and every decision's transaction checks that term first, so a frozen old
leader writes nothing. Every 5 seconds the leader reads the scheduled flows of every tenant and,
for each start due since the flow's latest scheduled run, adds a run keyed by flow and time with
its plan task, or records it skipped with the reason (switched off, paused, overlap, catch-up).
A schedule is five cron fields in the flow's time zone or an interval of a minute or more.
A flow whose dataset is read from a table of slices (`fc.Slices`, a row per store, #94) has an
entry per row, on the row's schedule or the flow's: each row's runs name its slice
(`fcon.run.slice`), are keyed by flow, slice and time, and resume, overlap and queue apart from
the other rows'.

## Events and readiness

**Events** (#37, ADR 0038) are pushed into a dataset declared with `fc.Events()`. Storing them
(`fcon_server.events.inbox`, called by the webhook receiver and by `fcon data push`) is one short
transaction: each event's id is taken once in `fcon.inbox_event_id` (a repeat is counted, not
stored), the event lands in `fcon.inbox_event`, split by day, in the slice its key's hash names,
and that slice gets its seal task in the flow's day's run, due a few seconds later or at once
when many wait. When the dataset's source can fetch, every event is kept by its key alone: one
that sends the whole record, or says it was deleted, has the rest dropped at the edge, and the
source is asked for the record as it is now; only an event with no key to be found, or whose two
keys differ, is refused. That seal task is *hosted* (`task.is_hosted`): a worker hosting the package
claims the slice's events row by row, sends their records (or, for events that only name a
record, the keys to `fetch`, once per key) to the host, which runs the dataset's transforms and
shape check as on any read, and seals what comes back in one transaction that marks the events
done. A full event older than the newest one kept for its key (`fcon.inbox_key`) is done without
being sealed. Keys the fetch could not answer wait with a growing wait, then are set aside. Numbers
stay exact decimals from the pushed file to the version.

**Webhooks** (#58, ADR 0043): `POST /hooks/<dataset>` (`fcon_server.hooks`, opened by the gate
like `/api/`) takes a dataset declared `fc.Events(secret=..., signature="hmac-sha256")`. The
receiver (`fcon_server.events.webhooks`) caps the body at 1 MiB, then in one transaction opens the
webhook secret, a secret of the source's connection, with the server's `FCON_ENCRYPTION_KEY`,
checks the HMAC-SHA256 of the exact body in constant time, and only then parses the events
(`fcon_server.events.envelope`, shared with `fcon data push`) and stores them. Every refusal before
a good signature answers the same 401. A webhook secret is never handed to a package host. A
pushed dataset whose source has `list_all()` and whose flow has a schedule is compared in full:
the plan makes one complete read per hash slice, through `list_all()`.

**Readiness** (`fcon_server.events.readiness`): a flow declared with `when_ready=fc.Ready(...)`
waits for its datasets to be read through a period (an hour or a day, in a time zone), or
delivered through it to a route, per value of a split field. On each tick the scheduler's leader
checks the periods holding data read or pushed in the last 7 days, stores each one's state and
what it waits for in `fcon.readiness_period` (a source that yields `Block(closed_through=...)`
moves the dataset's row in `fcon.dataset_closure` forward when the block's version seals, and
the dataset counts as read through every period ending by then) and fires a ready one by adding a run started by
`readiness`, keyed by period, split value, firing and try, in the same transaction that marks it
fired. Late data fires once more, or is warned about or ignored. `fcon readiness` lists and
closes periods.

Nothing expires yet: retention, emptying whole days (ADR 0039), is #126. The keeping times
default to 180 days.

## Two reads of one slice: tickets, ways and the checks of a full read

A pushed dataset's comparison can take an hour, and its events go on meanwhile (#206, ADRs 0053 to
0055). So two reads of one record can overlap, and the one sealed last may hold the older copy. The
newest version must still win (Q-19).

**Tickets** (`fcon_server.data.tickets`, ADR 0053). A ticket is a number from the database sequence
`fcon.read_ticket`, as a shop's queue machine gives them. A read draws one before each question to
its source (*asked*), committed before the question goes out, and one in the transaction that
stores each block (*answered*). A list or a poll is one question; each request to fetch keys is
another. Each block keeps both, and each row of record state keeps those of the block that last
settled it. No clock decides anything: a clock set back would make a later read look older.

The seal compares each copy with the kept record, under the slice's sealing lock
(`fcon_server.data.sealing`):

| The copy, against the kept record | What happens |
|---|---|
| Same content (or "gone", and already gone) | Unchanged; the kept tickets move up to the later of each |
| Asked after the kept answer, or answering the same question | Newer: written, or deleted |
| Answered before the kept one was asked | Older: left out, counted in the seal's log line |
| Overlapped, with other content | Not sure: left out, and the record is asked for again |

Example: a comparison asks (ticket 10) and stores order 1001 as "paid" at 30. Meanwhile the shop
ships it; the event's fetch asks (15), gets "shipped" (16) and is sealed. At the comparison's seal,
10 to 30 overlaps 15 to 16 and the content differs, so "paid" is left out and order 1001 is asked
for again (asked 41). 41 is after 16, so that answer wins. A record kept before the upgrade has no
tickets: any copy is newer.

For a pushed dataset every answer settles its record, also one that changed nothing: a record
found unchanged, one the transforms or the shape check left out, and one the hub never held that a
fetch found gone (a row "not there", shown on no page). Else a price that went 10, 12, then 10
again could see a comparison's 12 written over a fetch's newer 10. It costs a comparison two numbers
written on every record it listed: about 100 s a million unchanged records on a laptop (task 3.14).

**Asking again** (`fcon_server.events.inbox.ask_again`). A run's seal, and a poll's seal partway
through its read, stores a trigger event in the inbox for each record it wasn't sure of, in its own
transaction; the slice's event seal task is
added in the next (or by the sweeper). An event seal stores no new question: what it isn't sure of
is its own event's, which waits for its next try, as a failed fetch does: 30 s, 2 min, 10 min, then
every hour. Once the dataset's `retry-for` has passed (7 days by default), the record is set aside:
"it kept changing while it was read: send its event again". Only a dataset whose definition in
force has `fetch` asks again; for a pushed one the copy is left out and counted, and a polled one's
read fails unsealed, its position kept, so its next poll reads the record again (a deployment took
its `pushes=` and `compare=` away meanwhile). Events waiting when the dataset no longer takes events
by key are set aside by their seal or the sweeper, saying so. A read of a version whose dataset
takes no events by key notes no tickets of what it finds unchanged, so it and a read of another way
never hold a slice together: whichever opened second, seeing the other once its own versions are
committed, steps back and tries again, a slice met as the records come included; an event seal's
read left open, of any way, is cleaned up by the read it holds back, a slice met mid-read too; a
wait for a read of another way spends a try, so one that never ends gives a lasting failure (#207).
An event seal's wait counts the try against its slice's events instead, its task ending: a seal task
added again finds their tries, and once the dataset's `retry-for` has passed they are set aside,
saying to sync the record again once that read ends.

**Sync by id and force push** (`fcon_server.syncing`, ADR 0060). An operator's sync is stored as a
request in `fcon.sync_request` (audited: who asked, the ids, a force push's reason, and the routes
ticked in `fcon.sync_route`). Each id becomes a trigger event in the inbox, in the slice
`slice_of` gives it, linked to the request. The slice's seal task gets the trigger `manual`, a
queued one is raised to it, and its manual events are claimed first. From there it is the event
seal: fetch, tickets, seal. When an event is marked done, it keeps its answer (`outcome`: changed,
unchanged, deleted, not found) from the record state its seal settled. For each id of a force push
answered "unchanged", the seal makes a `forced` delivery per ticked route and slice. Its keys are
in `fcon.forced_record`. When sent, it reads each record's newest copy from the version that last
changed it, through the route's approval rules and order. The answers page, the API and
`fcon datasets refresh` read the same answers (`fcon_server.syncing.answers`). For now this works
for a dataset fed by events whose source fetches by key, and for a polled dataset that declares
`pushes=` or `compare=` and whose source fetches (#207).

**Which slice** (`fcon_sdk.core.partitions.slice_of`). One function gives a record's slice: from the
record's own values when it has the record, and from the key alone only when the key decides it
(no split, or the key's hash); a dataset that takes events by key is split no other way. A read of
a key-hash split holds its position in the *whole slice*, a partition with no values, named "All".

**Ways** (`fcon.version.way`, ADR 0054). A slice has one open read of each way: `read` (a poll or
batch read), `comparison` (a pushed dataset's full read) and `fetch` (an event seal's fetch by key).
So events are fetched and sealed while their slice's comparison runs; two polls or two comparisons
of one slice still never run together. Where the dataset's definition in force has no `fetch`,
every read, an event seal's too, is of the way `read`, so they take turns, as before: nothing could
settle which copy is newer. A slice also has one open seal task of each kind, a run's and an event
seal's. A task's read opens its slice's version before it asks the source and holds it to its last
seal. A version opened by `fcon data read` has only its five-minute lease: a read that finds its
way held by one whose lease ran out cleans it up and goes on, and the command, should it come back,
stops ("another read took the slice over: read again"). Leases are written and judged by the
database's clock.

**The checks of a full read** (`fcon_server.worker.checks`, `fcon_server.data.missing`, ADR 0055).
Sealing infers no delete. When a complete read's list ends, its versions keep the list's asked
ticket, and the worker works out the *missing* records: present in the slice, not among the keys
read, and last settled before the list was asked for (one settled since was read by someone later,
so its absence says nothing). The same read task then fetches them by key, 100 keys first and 500
at a time after, in the order of their hash, through the host's fetch frame, with the dataset's
budget, `fetch-batch-size` and `fetch-time-limit`, and a fresh sign-in for each request:

| The source's answer for a missing record | What happens |
|---|---|
| The record | Stored as read: the list left it out |
| Not there | Stored as a delete, in the read's version |
| An error for now, or past the time limit | Asked again by the task's next try; after its last, kept, counted in the log, and the read sealed without it |
| An error for good, or no word about it | Kept, and set aside as "fetch failed" |

Every answer is stored in the read's version, so a budget wait, a crash or the next try goes on from
what is stored, and lists nothing again. A try is spent only when an attempt ends with no more
answers stored than at its start. Once 100 answers are stored, the first 100 in hash order judge the
list: more than 50 still there fails the read for good, "the source's list is incomplete", and
nothing is changed. All of a comparison's deletes so end in one version, and the mass-delete limit
sees their true number.

A source without `fetch` deletes nothing in a full read: the missing records are counted, logged
and kept. `fcon check` warns of such a dataset (`full-read-without-fetch`), and refuses a flow that
compares a pushed dataset on a schedule without `fetch` (`comparison-without-fetch`); the plan of
one published earlier, or scheduled by an operator, fails for good in the same words, and its events
go on. A switch, or recording, that takes `fetch` away from a pushed dataset whose last definition
had it is refused (`fcon_server.catalog.fetch_kept`). `fcon data read` is refused for a dataset a
flow reads. Where the source has no `fetch`, an event that itself says a record was deleted is
trusted, as the source's own word. The in-memory engine asks the source by key the same way, and
`fcon data read` of a whole file says its deletes itself. Where the source fetches, a delete a read's
own blocks report is only a candidate (#207): a complete read leaves it to this check, and a poll of a
dataset that takes events by key asks for it again through the inbox. A key-hash split's read of its
whole slice is a read of the whole source: its deletes go the same way, and a comparison through it
works out its missing records across every slice of the dataset.

## Several triggers on one dataset

A polled dataset can also take webhooks and a scheduled full comparison (#207, ADR 0061):

```python
fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Cursor("updated_at"),
           partition=fc.ByKeyHash(4),
           pushes=fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256"),
           compare=fc.Compare(schedule="0 2 * * *"))
```

- **A webhook is a notice to fetch.** Such a dataset takes events by key (its catalog item's
  `event_kind` is `trigger`), so its events go into the inbox and are fetched and sealed as a
  pushed dataset's are, with tickets, so the newest copy wins whichever trigger brought it.
  `fcon check` refuses `pushes=` whose source can't fetch (`webhooks-without-fetch`) and
  `compare=` whose source can neither list nor fetch (`comparison-without-list-or-fetch`).
- **The comparison's schedule is a dataset setting**, `full-comparison-schedule`: the code's
  value is the default, an operator sets another or `none` on the dataset's Settings page or with
  `fcon settings`, and clears it back. It is refused on a dataset that declares no comparison.
  The scheduler (`fcon_server.engine.scheduler`) gives such a flow a second entry, whose runs are
  marked `fcon.run.is_comparison` and counted apart from the polls, so a long comparison never
  holds back the next poll. A slice has one open seal task of a comparison and one of anything
  else, so polls are read and sealed while the comparison reads.
- **Read once** (`fcon_server.worker.plans`, `fcon_server.worker.reads`). A dataset split by its
  key's hash is read by one task on the whole slice, which holds the poll's position; the read
  sorts each record into its bucket, opening a version there. A comparison is one read on the whole
  slice, complete over every bucket, so its missing records and deletes are worked out across all of
  them. A
  complete read is refused as empty only when all its slices together kept nothing. A table of
  slices still reads a row each.
- **Splits by a value, a day or a month stay refused** (ADR 0061 point 4). `pushes=` and `compare=`
  go on a dataset split by its key's hash only (`triggers-on-split`), and the plan of a poll of a
  dataset split by a day, a month or a value fails for good, "not built yet". A record never changes
  slice on what this reads, so each route's slices keep their own delivery lines side by side;
  records moving between slices are designed in #250.
- **Within a slice** (`fcon_server.delivery.order`), deliveries go as on a single trigger. Every
  sender records a block through `recording.block_done`, told what it sent: a change sent that
  nothing went out for (a delete with nothing to delete, the route's own `Delete()` or skip)
  replaces the route's older set-aside and waiting records of its key, as a taken one does, so a
  resend can't bring back an older copy (a test reads the code to keep every sender on that path).
- **On the dashboard**, the dataset's page has a Triggers table: each trigger, its schedule in
  force (or "Off") and who set it, with a link to change it for a role that may.

## The host boundary: package code apart from the database

A package's code runs in a **package host**, a process started as `python -m fcon_sdk.boundary`
with no `FCON_*` variable and no database address in its environment (R2.17). Its **supervisor**,
in the worker, holds the database. They speak frames on the host's standard input and output: a
JSON header and an optional Arrow IPC body, each length-prefixed and capped before it is read;
nothing is ever unpickled (ADR 0031).

```mermaid
sequenceDiagram
    participant S as Supervisor (fcon_server.hosting)
    participant H as Package host (fcon_sdk.boundary)
    S->>H: read (package, dataset, position, settings read at the claim, the task's own secrets)
    loop each block
        H->>S: lookup (keys) when a transform looks up
        S->>H: lookup_result
        H->>S: block (records beside their source keys, cursor, counted calls)
        H->>S: calls (a block of the budget's calls), for a task with a budget
        Note over S: second shape check and key check;<br/>write the block and renew the lease in one transaction
        S->>H: ack (cancel asked for?) or stop (lease lost)
    end
    H->>S: end (done, cancelled, passing, lasting) or crash (out of memory)
```

The host runs the read, the dataset transforms and the shape check, masks the task's secrets in
every record, log line and error, and waits for the answer to each block. The supervisor masks
again, checks each record again, sets aside what fails with its reason, and writes the rest
fenced by the task's lease, so a lost lease writes nothing and a cancel stops at the next block.
A host that breaks the protocol ends its task with a lasting error and is stopped. How a host
ended without saying is classed as the task's doing (out of memory, a signal, the time limit) or
not (stopped for a lost lease or a stopping worker).

**Hosts kept apart (host-isolation, ADR 0046).** The image makes a fixed pool of host users,
`fcon-host-1` to `fcon-host-N` (`FCON_HOST_USERS`, 8). A worker with a pool runs as root with
four rights (`CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN`, `CAP_KILL`) and starts each host as a free
pool user, for the host's life: no other group, files private by default, its working and
temporary folder `/var/lib/fcon/hosts/<user>`, of that user and root's group. The host is started
as `python -I -m fcon_sdk.boundary <limits>` and, before anything of the package is on its path,
sets its limits on itself (memory, processes, open files), refuses tracing, sets "no new
privileges" and an empty set of capabilities (`fcon_sdk.boundary.lockdown`); the load check and a
connection's test start the same way (`fcon_server.hosting.process.Place`). A pool user is
cleaned before each host and after it (`fcon_server.hosting.cleaning`): the worker itself kills
every process left under it, then a short process run as the user empties its folder; the worker
stops a host by the same kill, and waits on it only with a time limit. A user whose processes
outlive the kills goes out of service. Built environments are the worker's, read by every host. The worker decides
its mode once at start (`fcon_server.hosting.isolation.prepare_hosts`): `isolated` after the
steps `fcon worker --check-isolation` prints all pass, else it refuses to start; `unisolated` on
purpose (`FCON_HOSTS_UNISOLATED`, hosts as the worker's own user); `development` with no pool. The
mode is on the worker's row (`fcon.worker.isolation`), in `fcon workers`, in the row's audit record
when unisolated, and, while a live worker runs unisolated, on every dashboard page an operator or
above sees. Hosts still reach the network.

**Route transforms run in the host, inside the `deliver` frame** (route-transforms, issue 55).
The supervisor sends a block's stored changes, one per source key, a delete with the key's last
stored content and every change with its stored pieces. The host runs the route's record
transforms, then its table transforms, numbers the pieces (`1001#0`, `1001#1`), turns a transform's `Delete()` into a
delete of each stored piece (a piece the record no longer makes, or a record skipped, gets no
delete and stays at the destination: a filter never deletes), calls `find` and `write`, and answers with
the outcomes and the pieces it sent, masked, which the ledger keeps; a reverse sends those
recorded pieces again and never reruns a transform. These rules are `fcon_sdk.core`'s, which the
in-memory engine calls too.

**Lookups are answered by the supervisor at the pinned commit.** A transform's `ctx.lookup`
sends a `lookup` frame; the supervisor resolves the dataset's name inside the task's tenant
only, and answers with its records as of a commit pinned at the delivery's (or the read's) first
lookup of that dataset: one `fcon.lookup_pin` row, written once, with a snapshot pin that keeps
that state from compaction. A retry finds the pin and sees the same state; a replay copies the
pins of the delivery it replays. The snapshot pin is let go when the delivery ends or the read is
sealed or cleaned up (a retried read pins the same commit again); the row stays, saying what was
looked up, and an owner that has ended looks nothing up. An attempt reads each key it looks up
once, only that key's record, and answers it again from what it read. The host answers a block with each piece's outcome and the source keys
its transforms skipped; a key with neither breaks the protocol. The in-memory engine answers
lookups from the state the other datasets had when the run started.

## Call budgets: blocks over the host's wire

A **budget** is a name the code gives a dataset (its reads and event fetches) or a route (its
deliveries and reversals); an operator sets its limits per environment, calls a second, minute,
hour and day and a reserved share for high-priority work (`fcon.budget`, audited). The **budget
service** (`fcon_server.budgets`) counts each budget's windows in `fcon.budget_window`, one row
per budget and window length, fixed windows in UTC by the database's clock, written by the
service alone without an audit record (ADR 0048). A task's budget and priority come from the
catalog when it is claimed (its dataset or route, its flow's or route's `call-priority` setting),
never from its host. When a dataset in the code reads through the budget from a source that can fetch
by key, urgent work (a sync by hand, an event) and scheduled work each leave the other a tenth of every
limit: the window's urgent calls are counted apart (`used_urgent`, ADR 0056).

```mermaid
sequenceDiagram
    participant H as Package host (shared web client)
    participant S as Supervisor (fcon_server.hosting.calls)
    participant B as Budget service (fcon_server.budgets)
    S->>H: read or deliver frame naming the budget
    H->>S: calls (want up to 50, the call's cost, the calls spent since the last report)
    S->>B: give back what the last block did not spend; take a block
    Note over B: one short transaction: every window locked<br/>in order, each checked and counted at once
    B-->>S: granted, wait until the window ends, or never fits
    S->>H: calls (granted n for s seconds) or wait or never
    H->>S: block, outcomes or end, each with the calls spent since the last report
    Note over S: an ending the host says gives back<br/>what the block did not spend
```

The shared web client keeps its block's calls, by its own steady clock, and asks again when a
call costs more than it has left; a wait or a never is raised in the connector's call as an error
its code can't catch. The host then ends the read, or the delivery's block, `waiting`, or lasting
with the reason. The supervisor parks the task (`waiting`, reason `budget`, `waits_for_budget`,
not before the full window's end, no try spent): a read keeps its open version, cursor and read
lock, its versions' lease let go, and its next claim resumes from the cursor; a delivery's
attempt ends kept, the delivery moves from applying back to waiting with the park, and its next
start sends the block again under its idempotency keys; an event seal hands its events back
untried. The park locks the budget's window rows first and looks again, so a task whose block
fits by now is queued at once, and a read or seal asked to cancel ends cancelled there. A delivery's blocks, and a seal's
fetch, are cut to the calls the budget's smallest window allows, so each finishes in one window.
Only work
that could never finish fails at once: one call whose cost is over the shortest window's
allowance (R6.12; the owner, 23-Dec-2026). Work that needs more calls than a window allows waits
and carries on. The budget's
waiters are woken together, in one statement: when calls given back leave room for a call at
normal priority (the urgent and the scheduled each when there is room for theirs), when an operator changes the limits, and by the scheduler leader's tick when
their window has ended. A
host that went without saying gives nothing back: its unspent calls are lost until the window ends,
slight under-use, never over-use.

## Workers

`fcon worker [--package <dir> ...]` runs a worker: it checks each package folder's code is the
version the catalog recorded, hosts its tenant's installed versions beside those folders (see
Switching versions without a restart), then claims tasks of four kinds (across tenants), at most
`FCON_WORKER_TASKS` at once, each on a thread of its own with its lease renewed every 10 s:

| Kind | Runs | Claimed by | Its effect, ended with the task in one transaction |
|---|---|---|---|
| plan | in the supervisor | any worker | starts the run, adds a read and a seal of the slice "All", or of each row's slice of a table (only the run's slice, when it names one) |
| read | in a host | a worker hosting its version | the source's blocks written, fenced by the task's lease; a table's slice read through its row's source, each record set to its row |
| seal | in the supervisor | any worker | the run's done reads sealed; the deliveries made, each with its deliver task |
| deliver | in a host | a worker hosting its version | one `deliver` frame per block; the ledger's answer decides the task's end |

Plan and seal run no package code, so a worker with no package still plans and seals; their
transactions are held to 10 minutes by `statement_timeout`. A read's host is stopped past an
hour, a deliver task's past 15 minutes on one block (the limit is each block's). A host runs one task at a time and never two tenants,
and goes back to an idle pool when its task ends, unless it crashed or was stopped. The worker
turns each ending into the engine's finish, retry, fail or cancel; a crash is counted on the
task, and a third fails it. A deliver task follows its delivery: the ledger counts the tries,
and the task ends done, failed or queued again (spending no try) as the delivery's attempt ends.
A worker writes a heartbeat row (`fcon.worker`) every 10 s; `fcon workers` lists the live
workers, how each runs its package hosts, those silent for 30 s as gone, the waiting work by
kind, and the versions waiting reads and deliveries need that no live worker hosts.

The lines a read's or deliver task's package logs are masked with the task's secrets, logged by
the worker, and kept in `fcon.task_log_line`, up to 10,000 per task, written in batches of 100,
set-based, without an audit record (ADR 0037). Each names its task, run and attempt.

A worker hosting packages also runs the connection tests asked for on the pages: before a task,
it claims the oldest request in `fcon.connection_test_request` (across tenants) for a version it
hosts, queued or with its lease run out, `FOR UPDATE SKIP LOCKED` with a lease of two minutes by
the database's clock. It runs the connector's test in a host of its own, as the person who asked,
with its `FCON_ENCRYPTION_KEY`; the outcome, or why the test could not run, becomes the
connection's last test, logged under `fcon.connections`; the request is then marked done.

## The dashboard's run pages

The overview (`/`), the runs (`/runs`), a run, a task and a run's whole log are rendered by
`fcon_server.run_pages` from what `fcon_server.dashboard` reads, in the signed-in user's tenant
only. Lists are paged by key; each page's changing part is a template partial of its own, ready
for HTMX. A task's record keys are read from its stored record blocks (a read) or its delivery's
answers (a deliver task), the key column only, never the values. One script of the site's own,
`static/fcon.js`, keeps a form from being sent twice.

The run actions are forms on these pages, shown to an operator only (a viewer sees none, and a
post is answered 403): Run now on the runs of one flow, Cancel run on a queued or running run's
page (never a day's run), Retry on a failed task a retry can requeue. Run now and Cancel run go
through `fcon_server.dashboard.actions`, Retry through `fcon retry`'s service; each posts the
version or flow its page read, with a Reason field in a protected environment (`FCON_PROTECTED`),
and is audited. Run now is the engine's run by hand with its plan task, one run per row of a
table of slices, queued behind a run of its flow still going. A press that works is answered
with a redirect to the page of what it changed; a refusal with that page and its text (400 for a
reason needed, 409 for changed since read or a move the engine refuses).

## The dashboard's Connections pages

The Connections list (`/connections`) and a connection's page (`/connections/<name>`) are
rendered by `fcon_server.connection_pages` through the same service as `fcon connections`
(`fcon_server.connections.viewing` and `.changing`), so the page and the command show and change
the same values under the same rights: an operator's, refused to a viewer (403). The page shows
each setting's value in force and its source (`code`, `operator: <who>, <when>` or `not set`),
and each secret only as Set or Not set, with who changed it and when. Edit, Clear and Set or
Replace a secret are plain forms, opened in their row by address (`?edit=`, `?secret=`), each
posting a reason and the version the page read; a change is answered with a redirect back, a
refusal with the page and the refusal's text (400, or 409 when the value changed since it was
read). The server seals a secret set on the page under its own `FCON_ENCRYPTION_KEY`; no answer
holds a secret's value.

The server has no package code, so Test connection on the page queues a request in
`fcon.connection_test_request`, naming a package version that uses the connection and that a
live worker hosts (heard from within 30 s); with none it answers 409 and queues nothing. One
request per connection is open at most (a unique index on open requests), so a second press
sends no second test. While it is open the page shows "Testing…" and refreshes itself every 2 s
by a `<meta http-equiv="refresh">`, no script; a worker runs it (see Workers).

## Connector packages: the six layers

A connection to another system is built in six layers (ADR 0041), each changed by someone
different and without touching the others:

1. **The connector kit** (`fcon_sdk.kit`): what a connector package is built with:
   `ConnectorPackage`, `Stream`, `Operation`, `Capabilities`, and the check of a connection's
   side before a call.
2. **A connector package**: the code that talks to one system or protocol, a Python
   distribution of its own, released and versioned apart from any flow. It declares its
   connection's settings (secrets marked), what it can do (how it reads, how a write is safe
   to repeat, its deletes, its call limits), its named streams (reads) and operations (writes)
   with their keys, change detection, defaults and the options a flow may set, and a
   self-check. It registers under the `fcon.connectors` entry point, so a package someone else
   wrote is found the same way. Built-in packages live in `packages/connectors/fcon-connector-<system>/`
   and templates in `packages/templates/fcon-template-<name>/`, each one distribution and a
   member of the uv workspace; the product's three packages never import either.
3. **A connection**: a name, such as `shop-till`, with a **read side** and a **write side**,
   each with its own settings and sealed secrets, kept on the server as `read.<name>` and
   `write.<name>` (see Data below). A read's task is handed only the read side, a write's only
   the write side; a side with no value stops the call before it reaches the other system
   ("read not configured", "write not configured"). A package signs in by one fixed kind, or
   offers several (`SignInChoice`: none, an API key, a user and password, OAuth2 by client details
   or by refresh token), and an operator chooses one for each side (ADR 0057). The kind is a
   setting of the side, `read.sign_in`, versioned and audited as any other. The connection's page
   saves the kind, the address and the values in one transaction; the command line sets them one at
   a time. A side whose kind lacks a value, or whose secret was set for another address, fails its
   work before any call; the page, `fcon connections show` and the switch-on checks call it not
   ready by the same rule. Another kind, or another address, removes the secrets kept for the old one.
4. **A binding**: a flow uses a stream or an operation by name
   (`till.stream("invoices", connection="shop-till")`) and gets today's `Source` or
   `Destination`, carrying which package, version, stream or operation and side it is. Any
   option the package does not let a flow set is refused when the code loads. A flow can add a
   stream or operation of its own on the package's connection, or build on one, without
   changing the package.
5. **The flow**: datasets, routes and flows, unchanged; a dataset takes its stream's key and
   change detection unless it gives its own. The flow package's lock file pins each connector
   package at an exact version.
6. **Runtime settings**: what an operator sets per environment, on the connection's sides and
   the catalog's entries.

The catalog records, with each dataset and route, the package, version, stream or operation and
side it is bound to, and with each package version the connector packages it uses, whole
(`fcon.connector_package_use`). The server never imports a connector package: it reads only the
catalog. A package's code runs in the package host, as flow code does. Testing a connector
package's connection runs the package's self-check there, the only task given both sides: each
side signs in, each stream reads one block, each operation tries a write that changes nothing
where it can; the server adds a warning when both sides share their credentials (one client id, API
key or user counts as sharing), and keeps the
lines with the test. Each self-check and each refused binding logs one line on `fcon.connectors`.

A package may offer *general* streams and operations, for any table or report of its system: the
flow names what it reads or writes, its key and how change is found when it binds one (`general=`,
`needs=` on `Stream` and `Operation`); the self-check reports a general stream as not tried, since
only a flow names what it reads. The Postgres package's `table` and `query` streams and its
`upsert`, `replace_slice` and `append` operations are general, and so are the HTTP package's one
stream and one operation, both named `records`.

## The package registry: publishing a package version

A team's flows reach a server as a package version: one file, `<package>-<version>.fcon`, that
`fcon build` writes (ADR 0045). It is a zip of the project's wheel, `pylock.toml` (every library
the package uses at one version with its hashes, for Linux on x86-64 and ARM64; the product's
own packages and what only they need are left out, since a worker's host has them) and
`manifest.json` (name, version, summary, the flow library's contract version and the catalog).
`fcon build --bundle` adds the libraries' wheels, for a server that reaches no package index.

`fcon publish <file> --env <name>` streams the file to the server (`PUT
/api/v1/packages/<package>/<version>`), which keeps it in its **registry**, per tenant, in
Postgres (`fcon_server.registry`):

- **Storage** behind one small interface (`RegistryStorage`): a file is kept once per tenant,
  keyed by its SHA-256, in 1 MB chunks written each in a short transaction, marked complete only
  once what was kept is read back with the right hash. Chunks are never audited; the file's and
  the version's rows are.
- **Checks**, in order: the caller's right (an operator or above, or a token that may only
  publish), the declared length against the file cap, the rate (attempts by the token or user in
  the last hour), the version number (never reused), the quota's room, the checksum, the zip's
  directory before it is opened, the manifest and lock (read with caps; the code is never
  unpacked or run), then each library wheel.
- **Libraries** come only from the environment's package indexes (`fcon registry indexes`, PyPI
  when none is listed), asked for the lock's file name and hash through the simple repository
  API; an address in the lock is ignored, and no page outside an index's own address or on a
  private network is fetched. A bundled file's libraries are taken from it behind the same hash
  check. Each wheel is kept once per tenant and linked to every version that uses it.
- **Limits**, set by an administrator with `fcon registry limits`: a 500 MB file, a 10 GB
  registry and 20 publishes an hour unless set.
- **The sweeper** removes versions and files left incomplete for a day, so a publish that broke
  can simply be run again.

**Forms** have a size limit, 1 MB, which the gate checks as they arrive; only the Packages page takes
a file. Webhooks and the API have limits of their own.

**From the dashboard** (#189): the Packages page's form posts the file to `/packages`, for an operator
or above. The gate reads only the form's first field, its token, before it lets the file through
(`fcon_server.gate`); the file is written to a temporary file as it arrives, under the same cap
(`fcon_server.uploads`), and, one file at a time, `fcon_server.registry.publishing_files` reads its package, version and
checksum and calls the same `publish`. "Install it now" then asks for the install as the package's
page does.

Publishing only keeps a version.

## Installing, withdrawing and uninstalling a version

`fcon install <package> [<version>] --env <name>` (OpenSpec change `package-install`, #67) posts
to the API, which marks the version installing and adds one row to `fcon.install_request`; any
worker claims it, across tenants, with a lease, as it claims a connection's test:

```mermaid
flowchart LR
  op["fcon install"] -- "POST .../install" --> api["fcon server<br/>install route"]
  api -- "installing; one request" --> pg[("Postgres")]
  worker["fcon worker"] -- "claims; reads the file and wheels" --> pg
  worker -- "unpacks into" --> cache[("FCON_WORKER_CACHE<br/>one folder per file")]
  worker -- "describe, time limit, 1 MB output" --> check["load check<br/>package code, no secrets"]
  worker -- "the answer, as bytes" --> pg
  api -- "checks the answer, records the catalog" --> pg
```

- **The environment** is a folder of the worker's cache (`FCON_WORKER_CACHE`, default
  `~/.cache/fcon/environments`, or `/var/cache/fcon/environments` with a pool of host users, which
  every host must read), named by the package file's SHA-256: the project's wheel and,
  for each library, the wheel this machine loads, read from the registry with every hash
  checked again and unpacked as an install into a folder would (no member may leave it; 100,000
  files and 4 GB at most), built in a temporary folder and renamed into place. No index is asked.
- **The load check** runs `python -m fcon_server.worker.describe` on the worker's Python with
  that folder on its path and a host's environment (no `FCON_*` variable), for 60 seconds at
  most, its output read up to 1 MB. Code that fails on import refuses the install; a crash
  gives it back, and the third refuses it.
- **The server** reads the worker's answer as untrusted: JSON within 1 MB and 64 levels, every
  name under the package's own and no other package's, no flow switched on by its code. It
  records the catalog as `fcon catalog record` does, every new flow off, and marks the version
  installed, in one transaction; or refused, naming the check. The install route finishes an
  answer while it waits (45 seconds); the scheduler's sweep finishes any other.
- **Withdraw** marks a version withdrawn: no install chooses or installs it. Unless it is
  installed, its file's bytes are removed (its row stays, as the version names it), and so are
  those of each library wheel no version with a file uses. **Uninstall** is refused while a task
  of the version is unfinished; the worker's cache, cleaned at its start and hourly, then drops
  its environment, as it drops any unused for 7 days. Its catalog, runs, data and audit stay.

An install keeps the version's definitions in the catalog, each tied to its stable entry (a new
name gets a new entry, out of the code until the version is switched on); the catalog's entries
stay on the switched-on version.

## Switching versions without a restart

`fcon switch <package> <version> --env <name> [--reason <text>]` (OpenSpec change
`package-switch`, #68; ADR 0045 point 4) asks for a switch: the API checks the version and
writes the package's state row (`fcon.package_state`: the switched-on version, the switch's
target, `switching` or `failed`, its failed starts and last error, at its row version). The
version switched on serves until a worker has started the target:

```mermaid
flowchart LR
  op["fcon switch"] -- "POST .../packages/{p}/switch" --> api["fcon server<br/>checks the version"]
  api -- "state row: switching to B" --> pg[("Postgres")]
  worker["fcon worker<br/>every 10 s"] -- "reads the versions to host" --> pg
  worker -- "builds B, load check, host in a free slot" --> host["host of B"]
  worker -- "first started: B switched on,<br/>catalog moved, dropped flows' work cancelled,<br/>their deliveries moved to B or ended" --> pg
  worker -- "a failed start, with its error" --> pg
```

- **The checks at switch-on**: the version is installed and not withdrawn; one older than the
  version switched on has served here before (`first_served_at`); each connection its entries
  use has every secret and every required setting; no flow of another package that is on waits
  for a flow the version drops or has off, and no flow it has on waits for one of another
  package that is off (R2.20). A refusal names the check and its fix, and is audited.
- **The workers**: every 10 s each worker reads its tenant's installed versions to host (switched
  on, a switch's target, or used by an unfinished task) and hosts them beside its folders, a
  folder winning over the registry's version of the same name and number. A target is started
  when its environment is built, its code passes the load check, and a host of it starts in a
  free or freed host slot; the heartbeat then reports it. The first worker that starts it takes
  the switch live in one transaction at the row version it read; a worker that lost the race
  carries on. A task is claimed only by a worker hosting its version for its tenant.
- **Retries and failure**: a failed start is counted on the row with its error; each worker waits
  1, 2, 4, 8, then 10 minutes before its next try; the tenth failed start fails the switch, and
  the version before it stays on. `fcon switch --cancel` ends a switch in progress or a failed
  one; `--restart` starts a failed one again from no failed starts. A switch to the version already
  on its way leaves it, and its count, as it is.
- **The catalog follows the switched-on version**: entries move to it; each flow keeps its on or
  off switch, a new flow starts off, a flow the version no longer has leaves the code and its
  queued or waiting tasks are cancelled. Runs started keep the version they started on.
- **Retries of work** run on the version the task names; `fcon retry` of a task whose version is
  no longer installed is refused unless `--on-switched-on-version` is given.
- `fcon packages --env <name>` lists each package's switched-on version, its checksum, and the
  switch in progress or failed; a withdrawn version still switched on is flagged. Withdraw of
  the switched-on version is allowed and flagged; uninstall of it is refused.

## The dashboard's Packages, Flows and Workers pages

Three pages (OpenSpec change `packages-flows-workers-pages`, #173) read and act through the services
the command line and the API use, so the rights, the refusals and the audit are the same:

- **Packages** (`/packages`, `fcon_server.package_pages`), for an operator or above: each package's
  switched-on version and state, in the words of `fcon packages` (`registry.state_words`). A
  package's page lists its versions, newest first, a page at a time (`registry.package_versions`).
  Install is answered at once with a redirect; after the answer, the request waits for the worker
  and finishes the install, as `fcon install`'s route does before its answer, four at once at
  most, and the sweeper finishes one this leaves. Switch leads to a confirmation at an address of its own
  (`registry.switch_preview`): the flows added, dropped, renamed and staying, read without a lock,
  or each switch-on check the version fails with a link to the connection, flow or package that
  fixes it; a connection's page shows the fields an installed version names before its switch. A switch in progress can be cancelled there, a failed one tried again.
- **Flows** (`/flows`, `fcon_server.flow_pages`), for an operator or above: each flow the code
  declares, its switch, its schedule in force and where it is from, and its last run
  (`catalog.flows`). A flow's page shows every setting in force; its switch, schedule and time zone
  are changed there, through the operator settings' service.
- **Workers** (`/workers`, `fcon_server.worker_pages`), for anyone signed in: what `fcon workers`
  lists, how a worker isolates its hosts only to an operator or above.

Each form posts the version its page read (of the package's state, which a worker's failed start
does not move, or of the operator's value; 0 when there is none yet). The service refuses another version, so a page read before
someone else's change overwrites nothing (409), and writes nothing for what is so already, so a
second press changes nothing. In a protected environment a switch and a flow's change need a
reason. While an install or a switch is in progress the package's page refreshes itself every 5 s by
a `<meta http-equiv="refresh">`, unless it asks for a reason or answers a refusal, or no worker is
running (then it says to start one). The refresh's address carries `refreshed=1`, which the gate
does not count as use, so a page left open is still signed out for idleness.

## The dashboard's Routes, Data, Holds, Overview and Administration pages

These pages (OpenSpec change `dashboard-pages`, #174 to #177 and #188) follow the same rules: a
service checks the right and writes the audit record, a form posts the version its page read, a
list is paged by key, and what a page is narrowed to is in its address. A page looks through a
bounded number of stored blocks and versions, then offers to look further or says why it can't.

| Pages | Who | What they read and change |
|---|---|---|
| **Routes** (`/routes`, `/deliveries/<id>`; `route_pages`, `delivery_pages`) | operator | Each route's state, open work and last delivery; its deliveries, the failed ones grouped by their last attempt's error; its set-aside records, sent again or dismissed with a reason (`delivery.acting`); pause for 1 hour, 4 hours, 1 day or 7 days, resume, switch, settings. A delivery's counts, attempts, answers and what was sent; **Retry** on a failed one requeues its last task, as `fcon retry` does |
| **What waits** (`/routes/<name>/what-waits`; `waits_pages`) | operator | The approval settings, which of them the flow requires, and how many of the last 7 days' changes each rule or limit would have held, a value tried and not saved included; every delete, new record, update and flow precondition as a tick box (`waits_choices`: the fewest setting changes), and a rule made by choosing its column, condition and value (`rule_maker`), written with symbols (ADR 0059) (`delivery.trying`: 20,000 changes at most, each rule counted alone whatever the mode; no count of a rule with a limit for someone without the personal-data right, where the dataset has personal fields) |
| **Holds** (`/holds`; `hold_pages`) | approver, an operator or above | The holds, waiting ones first, oldest on top; one by reason, by the route's group field or by record; a confirmation that says what a decision will do, then the decision |
| **Data** (`/data`; `data_pages`) | anyone signed in; settings changed by an operator | The datasets, their slices and versions; two versions compared, at most 200 versions and 20,000 changes apart; one record by its key, through its versions and on each route |
| **Overview** (`/`, `/flow-picture`, `/record-counts`, `/readiness`, `/budgets`, `/search`; `overview_pages`) | anyone signed in | Today's record counts and what needs a look; the flow picture, an SVG placed and drawn on the server (200 boxes at most) with a table of the same links under it; record counts for today (UTC), the last 24 hours or a day; the periods flows wait for; the budgets; the header's search, for part of a name or exactly a record's key |
| **Administration** (`/users`, `/tokens`, `/audit`, `/registry`; `user_pages`, `token_pages`, `audit_pages`, `registry_pages`) | administrator | What `fcon users`, `fcon tokens` and `fcon registry` do (ADR 0050), and the audit log, narrowed by who, action, kind and item. A new token is shown once, in the answer to its form |

**Personal data.** On the Data pages each field a dataset's definition names as personal, now or
in any older definition, and the person key, reads `****` for everyone, in a slice's name too
(`data.masking`). On the Routes, delivery and Holds pages, in `fcon holds` and in the holds API, a
slice's name is whole for a person with the personal-data right only. What a route sends is made by its transforms, which may have renamed such a field:
so a hold and a delivery show values only to a person with the personal-data right, and the others
see keys, kinds of change, rules and counts, and `****` for a destination's id that is a key a
transform made. What was there before a change sent is what the route had sent last (at most 200
blocks of answers back): what an approver was shown is deleted once the changes are sent (ADR 0049).
The right, like the approver's, is given on the Users
page or with `fcon users`, and is read with each request. The server's access log leaves out an
address's query, which may hold a key searched for.

**Deciding a hold.** A hold of up to 5,000 changes is read whole, grouped, and shown with the
biggest change first by the fields the route's `review` names; a bigger one is shown in the order
it is kept, as it is to an approver without the personal-data right, since the order would tell
them how big. A group is named by one of its changes, never by its value or a digest of it, which
could be guessed. Deletes are approved apart from other changes; a delivery held as one, decided
whole, asks for a tick for its deletes. The hold's row version makes a second press decide nothing.

**Record counts** are by when the data was read or the delivery made: new, changed and deleted
records from the versions sealed in the period, unchanged ones from the read tasks that ended in it
(a read from the command line has no task, so its unchanged records are not counted), and what has
become by now of the deliveries made in it. An API token's last use is kept to the hour, so a busy
token adds at most one audit record an hour; the audit page leaves those out.

## The dashboard's Connectors pages

The Connectors list (`/connectors`) and a package's page (`/connectors/<package>/<version>`) are
rendered by `fcon_server.connector_pages` from the same service as `fcon connectors list`
(`fcon_server.catalog.connector_packages`), in the signed-in user's tenant, for every role; they
change nothing. A package is listed while the latest recorded version of a flow package uses
it: the list shows its name ("Connector for Till"), version, how many streams and operations it
has, and the flow packages that use it; its page adds what it can do, its connections (linked to
their pages), the flows that go through it, and its streams and operations. A package no
recorded code uses at that version is not found.

## Code: the three packages

| Package | Holds | Never |
|---|---|---|
| `fcon-sdk` | The library flows are written with: declarations, connector base classes, settings and secrets, reading a package's declarations and writing its catalog file; `fcon_sdk.core`, the pure rules the server and the in-memory engine both run (ADR 0025); `fcon_sdk.engine`, the in-memory engine that runs a flow in one process; `fcon_sdk.testing`, the test kit and the contract scenarios every engine passes (ADR 0026); and `fcon_sdk.boundary`, the package host and the frames it speaks | imports the server or the command line |
| `fcon-server` | The web app, the store (database access), users and sessions, the catalog and operator settings, stored data, the engine, the supervisor's side of the host boundary; imports the flow library's core and boundary | is imported by flow code |
| `fcon-cli` | The `fcon` command | holds business rules of its own |

Beside them, the built-in connector packages (`packages/connectors/`: HTTP, Postgres, DuckDB) and
the templates (`packages/templates/`) are distributions of their own, which the three never import
(see Connector packages above). The templates are example flows on the built-in connectors
only: `erp-materials-to-pos` sends ERP 1's materials and prices to POS 1 and into Postgres, and
`pos-sales-posting` reads POS 1's bills once and sends them to ERP 1 as sales, into Postgres and
into a DuckDB report; `table-to-warehouse` copies a Postgres table into DuckDB, `api-to-warehouse`
a JSON web API's list, and `webhook-to-api` fetches each record a signed webhook names from one
API and writes it to another (#59); `currency-rates` keeps the daily rates of a free public web API in
Postgres, the one that runs on live data (#295). Ready-made connectors, each for one vendor's system, with their simulated
systems and templates, live in their own repository, fcon-ready-made-integrations, and install like
any third-party package (ADR 0063).

## The simulator: simulated systems for development and tests

`simulator/` is a uv project of its own, apart from the product's workspace, lock and image
(ADR 0040). It never runs in production: it refuses to start when `FCON_ENVIRONMENT` is
`production`.

```mermaid
flowchart LR
  person["Developer or tester: the control page"] --> sim["fcon-simulator: one process"]
  tests["Acceptance and connector tests: the control API"] --> sim
  connector["A connector, in a test environment"] -- "the system's own calls" --> sim
  sim --> plugins["Simulated systems: modules fcon_simulator.<system>, found by entry point"]
  sim --> file[("The state file: SQLite")]
```

| Part | What it does |
|---|---|
| `fcon-simulator` | The app: the control page at `/`, the control API under `/api/`, each simulated system at `/systems/<name>/`; its state kept in a SQLite file across a restart, reset to a starting set |
| `fcon_simulator.kit` | What a simulated system's module is written with: entry kinds, starting set, routes, scenarios; `SimulatedSystem.app()` serves one system alone, for a connector's own tests |
| `fcon_simulator.<system>` | One module of `fcon-simulator` per simulated system (R13.21), each listed under the entry point group `fcon_simulator.systems` in that package's own `pyproject.toml`: ERP 1 is `fcon_simulator.erp`, POS 1 `fcon_simulator.pos`, each with its `openapi.json` |
| `fcon_simulator.erp` | ERP 1, a light, generic ERP (ADR 0063): behind OAuth2 client credentials, it serves materials and prices as plain JSON, a page at a time and by what changed, and takes the sales the POS made |
| `fcon_simulator.pos` | POS 1, a light, generic point of sale (ADR 0063): behind OAuth2 with a refresh token, it takes items and prices, and serves bills and their lines, a page at a time and by what changed |

A simulated system may also come from another package through the entry point group
`fcon_simulator.systems`, as the ready-made repository's do; this simulator holds only the generic
ones.

How to run it and how to write a simulated system: [`simulator/README.md`](../simulator/README.md).

## Data: the catalog and operator settings

Each package version's flows, datasets and routes are recorded as data at install (the catalog,
ADR 0019): one stable entry per full name, such as `shop-flows.orders`, whose id never changes,
a rename only when the code names the old name, and each package version's own copy of every
definition. Later tables (versions, deliveries) point to the stable entry and to the package
version that made them. Beside the catalog, an operator's value per entry and setting; the value
in force is the operator's, else the code's, else the product's default
(`fcon_server.catalog`). An install keeps a version's definitions; switching it on moves the
entries to it (#68). `fcon catalog record <file>` still records a package version from a file of
its definitions, the file the flow library writes from the code
(`fcon_sdk.write_catalog`), with each connector's settings described as JSON Schema.

A connector can name its **connection**, such as `erp-prices` (`fcon_server.connections`).
The connections are the names the catalog's entries in the code use; a connection's settings
are its connectors' settings. An operator's value per connection and setting overrides the
code's default until cleared; a connection's secrets are stored only sealed with Fernet
under `FCON_ENCRYPTION_KEY`, which is kept outside the database (ADR 0036), and are never read
back, only handed by a worker to the host of a task whose connector names them. Every change
has a reason and is audited, a secret only as changed. `fcon connections test` runs a
connector's test in a package host with the stored values, and keeps each test's outcome. A
connection made by a connector package has a read side and a write side, each field named
`<side>.<name>` (`read.api-key`) in the same tables; a task is handed its own side's values only,
and its test is the package's self-check, whose lines are kept with the test (ADR 0041).

When the key is changed, `fcon secrets reseal` (`fcon_server.resealing`) seals again under the
current key everything the previous one sealed: connection secrets, the OAuth2 tokens of a side,
package indexes' passwords, and the keyed hash of a refresh token. It takes one row at a time,
locked, in a transaction of its own, across every tenant, beside a running server; a row keeps
its version and who changed it, and the run has one audit record in each tenant (ADR 0051).

## Deliveries: the ledger

Sealing a version makes one delivery per route that takes its dataset, for the version's slice
(`fcon_server.delivery`, ADR 0033). A delivery is a row with a kind (`live`, `starting`,
`catch_up`, `moved_out`, `replay`, `released`) and a state (waiting, applying, applied, failed,
held, skipped, superseded, reversing, reversed, lost). A route works a slice's deliveries in
commit order, one sender at a time: the sender takes a transaction lock on the route and slice,
starts the oldest open delivery, and holds a lease on its attempt that it renews while it works.
A delivery behind a failed, held or applying one waits; a paused route keeps its deliveries
waiting; a route switched off makes none.

A version's records go out in blocks of the route's `batch-size`: an operator's value, else the
one its destination asks for (`records_per_block`; the connector for JSON web APIs asks for 1, since
it makes a call for each record), else 5000. Each block has an idempotency
key, the delivery's id with the block's number, which the destination receives; a block done is
recorded once (`delivery_block`), so a sender killed part-way resumes at the first block not
done, and the destination's key makes a block sent but not recorded harmless. What the
destination answered for each record (applied, already current, refused, and the id it gave) is
kept with the exact payload sent, in Parquet blocks split by day (`delivery_answer`), with
secrets removed. Outcomes are counted on the delivery itself.

Around the ledger:

- **Cross-references** keep each record's id at the destination against its key, per route, so
  a later change updates that record there. An operator can correct one.
- **Set-aside records**: a record the destination refused is set aside while the rest go on, to
  be sent again or dismissed; a newer version of the key replaces it.
- **The approval gate** (issue #171, ADR 0049): a judged block crosses to the package host twice.
  A `shape` frame has the route's transforms run, writing nothing, and gives the pieces that would
  be written and what the flow's own precondition said of each; where a rule compares, a `current`
  frame asks the destination what it has (`Destination.current`), else the route's last sent value
  is read from the answers. The worker judges the pieces (`fcon_sdk.core.gate_judging`, so package
  code can't skip an operator's limit), commits what waits, then sends the rest in a `deliver`
  frame marked `ready`. What needs the whole delivery (a mass delete, a rule that holds its group
  or the delivery, a route that replaces slices) is shaped once in full before the first write,
  and its verdict kept with a fingerprint of the policy. A delivery that can't trip the gate keeps
  one frame a block.
- **Holds**: what waits is a hold, of records, of a group, or of a whole delivery, until a person
  with the approver right (on the user and on the token) approves or rejects it, whole or in part
  (`fcon holds`, or the Holds pages). Each waiting change is kept as it would be sent, with what the
  destination had, in zstd Parquet blocks (`kept_change_block`, written in bulk and never audited,
  ADR 0049); an approval sends that copy, in the original order, after reading the destination once
  more: a value changed there since waits again. Later changes of a waiting record or group wait
  behind it (`waiting_record`, `earlier`), and a delivery waiting whole holds back its slice's later
  ones. The in-memory engine applies the same gate.
- **Parent before child**: a route that names a parent route keeps a child record waiting until
  its parent's key has reached the destination, then releases it in a `released` delivery; after
  the route's `parent-wait-limit` the sweeper sets it aside, within 30 s (#209).
- **Route starts**: a route added to a live flow, or restarted, first receives each slice's
  state as of the last commit (a `starting` delivery reading a pinned snapshot, ADR 0034), then
  follows live.

The lock order, which every path keeps: the sealing locks, the slice counters, a route and
slice's lock, the delivery rows, the per-parent-key locks, then cross-references and waiting
rows. Only workers run deliveries, as deliver tasks (#82): no command sends one (#209). An
operator's moves of a delivery (retry, skip, supersede, replay, reverse) and correcting a record's
id at the destination go through the server's API with a token (`fcon deliveries`), audited under
the token's user.
