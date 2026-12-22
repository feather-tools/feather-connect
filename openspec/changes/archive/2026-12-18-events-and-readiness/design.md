## Context

Batches are read into open versions, sealed with record state and commit numbers (issue 35),
delivered through the ledger (issue 36) and run as plan, read, seal and deliver tasks on workers
(issues 43, 44, 45, 82). The flow library already declares a pushed dataset (`fc.Events()`,
split by its key's hash into 4 buckets), knows a trigger dataset by its source's `fetch`, and the
catalog records each pushed dataset's event kind. The operator settings for this build already
exist (issue 34): `readiness-interval`, `late-data`, `keep-records`, `keep-versions`, the three
`fetch-*` settings, `keep-deliveries` and `keep-answers`; `fcon.set_aside_record` already takes
the reason `fetch_failed`, and `fcon.run` the start `readiness`.

This change builds build d of issue 31 (issue 37): points 1, 10, 11 and 12, with review rounds 1
to 3, and the engine design's rules for them (issue 42: a seal task created in the transaction
that stores an event; the fetch as a phase of the seal task, run in a host; a dataset fed by
events in its flow's day's run; readiness firings never skipped, queued by overlap, put back to
ready when their run fails). The questions on issue 37 (shape changes, connection hours, trimming
small rows, a source closing a period) are left out with the owner's recommended answers.

ADR `adr/0038` (the inbox) carries the reasons for the decisions that are hard to undo.
Retention, the emptying of old days (ADR `0039`, accepted), moved to issue 126 (owner,
18-Dec-2026): this change keeps all data, and the six keeping times default to 180 days.

```mermaid
flowchart LR
    push["fcon data push<br/>(stand-in for #58's receiver)"] -- "store_events: one transaction" --> inbox[("inbox_event, split by day<br/>inbox_event_id: taken once")]
    push -- "same transaction" --> task["the slice's seal task<br/>in the flow's day's run"]
    task --> seal["event seal, on a worker hosting the package"]
    seal -- "claim row by row" --> inbox
    seal -- "events or fetch frame" --> host["package host:<br/>transforms, shape check, fetch"]
    seal -- "seal_in, events marked done" --> data[("versions, record state")]
    data --> ledger["deliveries (#36)"]
    tick["scheduler leader's tick"] -- "check readiness" --> periods[("readiness_period")]
    tick -- "fire: run + plan task" --> runs[("run, task")]
```

## Decisions

### 1. The inbox: one row per event, split by day; taken once in a table of its own

`fcon.inbox_event` holds one row per event taken: its dataset, slice (the key's hash bucket,
known when it arrives, round 3 fix 2), its kind (`full`: the payload is the record; `trigger`:
it only names the key; round 3 fix 5), the record's key, the source's own `sequence` when it
numbers its events, the payload (JSON; none for a trigger; a full event may say the record was
deleted), and the CloudEvents-style envelope kept apart from the record (`event_id`, `source`,
`type`, `event_time`, `subject`, `correlation_id`; the M2/M3 rows of issue 31's "room left").
Its state is `waiting`, `done` (sealed into a version, or found unchanged; it names the version only
when its key's record changed in it, so a skipped one names none) or `set_aside`; a
claim adds a token and an expiry; a fetch that failed adds `tries` and a "not before". The table
is split by day on `created_at` like the record blocks (ADR 0023), so retention (issue 126) can
empty it a day at a time.

Taken once (point 8): Postgres can't keep a unique key across day partitions, so a small table
`fcon.inbox_event_id`, keyed `(tenant_id, dataset_id, event_id)`, is inserted first with
`ON CONFLICT DO NOTHING` (convention 13). An event id already there counts a repeat on that row
(`repeats + 1`) and stores nothing else. Its rows are trimmed with the inbox's days (issue 126).

Rejected: one unique index on the inbox itself (impossible across day partitions); keeping
taken ids only in memory or for a window (a retry from the source after a restart would be
taken twice).

### 2. Storing an event: one short transaction that also makes sure its seal task exists

`fcon_server.events.inbox.store_events(tx, dataset, events)` is the one way in; issue 58's
receiver calls it, and the stand-in `fcon data push` reads a JSON-lines file into it. In one
transaction per call: each event's id row, then its event row; the slice made if new
(`ensure_partition`, the key's bucket); and, for each slice that got an event, the seal task of
the dataset's flow (the first flow by name that is switched on; issue 42 round 3: a switched-off
flow's events wait, and the sweeper adds their task once it is on again) in the flow's day's run
(`add_run` with `started_by = 'day'`, the run's key making it once). The task's "not before" is
the database's clock plus `SEAL_EVERY` (2 s), so a few seconds of events seal together; once
`SEAL_AT` (500) events of the slice wait, it is moved to now (round 1, "fewer event versions");
only events a seal may claim count, not those behind an earlier event of their key that waits a
try.
A seal task queued again after a failure keeps the engine's retry wait (new events bring a
queued seal forward only while it has no ended attempt), and a retry by hand is
refused while the slice has its next seal queued; `fcon workers` names a package version a
queued seal needs and no worker hosts (adversarial round 2).
Q-18's 200 ms is one such transaction.

Checked at the edge: an event id is 1 to 200 characters, a key 1 to 200, a payload at most
256 KiB of JSON; a full event's key is its payload's key field, a text or a whole number (a
composite or decimal key is refused); a trigger names its key. A sequence is a whole number
within 64 bits, and no text of an event, its record included, holds a NUL (adversarial round 1).

Rejected: a seal task per event (a version every event, against round 1's "fewer event
versions"); a timer outside the database deciding when to seal (lost when the process dies).

### 3. The seal task of a pushed slice runs in a host

Issue 42 makes the fetch a phase of the seal task, run in the package's host, and the full
events' records need the dataset's transforms and shape check, which are package code too. So a
seal task of a pushed slice is *hosted*: a new column `fcon.task.is_hosted` (default false, so
every existing seal is unchanged) is set when the task is added; the claim gives a hosted seal
only to a worker hosting its package version, as it does reads; the supervisor runs it through
its hosted kinds (`worker/event_seals.py`). The task's package version is the flow's current one
when the task is added (round 2: event datasets move to new code after a deploy, since each
batch of events gets a new task).

Rejected: a fifth task kind (the engine design keeps four, and a kind's CHECK would have to be
replaced, not added to); a read task followed by a seal task per batch (two tasks and a second
claim for every few seconds of events).

### 4. Sealing events: claim, fetch, then seal under the sealing lock

The hosted seal task of a slice, in order:

1. **Claim** (its own short transaction), after the seal has opened its changes-only version of
   the slice, the slice's read lock, so a second seal of the slice waits: up to `SEAL_AT` waiting
   events of the slice whose "not before" has passed, or whose claim has expired, no more than
   fit in one frame of the host protocol, ordered by key, sequence, then the order they were
   stored, `FOR UPDATE SKIP LOCKED` (round 1 fix 4), marked with the task's claim token as the
   event-claim token and an expiry of the seal's time limit (or the dataset's `fetch-time-limit`
   when longer) plus a minute, by the database's clock. None claimed: the read is cleaned up and
   the task ends done. (Codex review round 1, issue 37.)
2. **Host** (the read protocol, issue 45): a read is started under the task's id, opening a
   changes-only version of the slice, which is the slice's read lock. The `read` frame carries,
   instead of a position, either the claimed full events' payloads in order (`events`), or the
   distinct keys of the trigger events (`fetch`). The host runs the source's `fetch` in batches of
   `fetch-batch-size`, once per key however many events named it (point 12); a batch that raises
   is logged and its keys left unanswered, its block naming them with how the error ended it, as
   a task's `end` frame would: for good (`fc.Fail`, a programming error) or for now (`fc.Retry`,
   with its wait if it gives one, or any other error); a key fetched as `Deleted(key)` is a delete. Then the
   dataset's transforms and shape check run as on any read, and blocks come back as on any read,
   written fenced by the task's token. A key's last copy counts (R3.22), so a key's events in the
   source's order leave its last one (R3.7). Since the events were claimed before the fetch
   began, an event stored during the fetch is not covered and stays waiting for the next seal
   (round 3 fix 4).
3. **Seal** (one transaction, held to the seal's time limit): the day's run locked, the claimed
   events checked still held by the token (a lost claim rolls everything back), the read sealed
   (`seal_in`, which takes the sealing lock and makes the deliveries; a version with no change is
   not stored, round 3); each claimed event whose key was answered marked `done` with its
   version; each event whose key went unanswered back to `waiting` with `tries + 1` and a "not
   before" of the schedule's wait for that try: 30 s, 2 min, 10 min, then 1 h for every later
   try (`RETRY_WAITS`, the owner, 18-Dec-2026), or the wait its fetch batch's
   `fc.Retry(after=...)` asked for when longer; or `set_aside` with a set-aside record
   `fetch_failed`, giving the last reason, once the dataset's `retry-for` (7 days by default)
   has passed since the event was stored; an event whose fetch batch failed for good is set
   aside at once, `fetch_failed`, with the reason; the task ended done; and, if events of
   the slice still wait, the slice's next seal task added (decision 2). Events are marked only in
   this transaction (round 3 fix 1).

**A record's newest event kept** (the owner's choice A, 17-Dec-2026, issue 37): a small table
`fcon.inbox_key`, one row per dataset and record key, holds the number and the own time of the
newest full event sealed for that key. At the seal, a claimed full event older than that row is
marked `done` without being sealed and counted as "older than the one kept"; the row is moved to
the newest event sealed, in the seal's transaction, whether or not the record's content changed
(record state is written only for changes, so it cannot carry the mark). "Older" compares event
numbers when both events have one, else their own times when both have one; an event with
neither is never older. Equal is older (it adds nothing). An event of a claim left unsent because
a newer one of its key in the same claim is sealed is done without a version. Trigger events are unaffected: they
fetch the record as it is now. The rows live while the dataset exists, like record state.

A worker dying mid-fetch leaves its read open and its events claimed: the sweeper reclaims the
task, the next claim of it cleans up the old read (as a read task does, fenced by the task's
token, also when the host fails) and, holding the slice's read lock, releases the events an
earlier attempt claimed before claiming again; fetching twice is harmless (round 3 fix 1). When
the slice already has its next seal task queued, the sweeper cancels the expired event seal
instead (a batch seal is never cancelled so: its run's read would go unsealed), and so does a live
attempt that would be queued again; that next seal cleans up (review rounds 2 and 3), locking the
orphan's task first. A seal claims nothing while every flow of the dataset is switched off. The
claim takes each key's events in the order stored; the source's number and time only decide which
one counts, after events older than the kept mark are left out. A fetch's records and deletes are
kept only for keys its batch asked for. A fetch is given
`fetch-time-limit` for each batch of keys, in all, and the worker's seal time limit does not cut
it short (a seal of full events keeps the seal's limit); past it the host is stopped and each key
counts a try. How a failure is retried depends on whether it is temporary or permanent (the
owner, 18-Dec-2026). Temporary failures are `fc.Retry`, any other error (the host's "passing"
ending, of the seal or of a fetch batch), and a key the fetch left unanswered or ran out of time
on: each counts a try on its events, which wait the schedule's wait, at most 1 h, or the wait the
source asked for when longer, and are never set aside by their tries: once the dataset's
`retry-for` (7 days by default) has passed since an event was stored, its next failure sets it
aside with the last reason, `fetch_failed` for a fetch, `invalid` for a seal. A host crash the
task caused counts a try the same way and is set aside as `invalid` at the dataset's
`fetch-tries` (7 by default, about 3 h 12 min); the engine bounds one task's retries, but the
slice's next seal would take the same events with a fresh budget. Permanent failures are
`fc.Fail`, a programming error, and a misfit under `on_invalid="fail_version"`: never retried. In
a fetch, the failing batch's keys are set aside at once as `fetch_failed` and the other batches
seal; in the seal, the failing key's events are set aside at once as `invalid` with the failure
as the reason (the host's end frame names a misfit's key; when the key is not known, every
claimed event is), and the claim's other events go back untried and seal on the next seal. A
slice waiting more than about an hour is for the alerts of #127. A wait that is no failure (another read holding a slice), a cancel, or a host
stopped for no fault of the task gives the events back untried. A seal never claims a key's
event while an earlier-stored event of that key waits a try, so a key's events seal in the order
stored even across retry waits; the slice's next seal waits until its first claimable event is
ready (adversarial round 4). A fetched
record of a key not asked for is dropped by the host and refused by the
supervisor; a record the dataset's checks refuse sets aside the key that was asked for. A source that is
down is the same as a fetch that fails: events wait, counted and visible, never lost (point 12).

Readiness for a trigger dataset is blocked while any of its events waits or failed (round 3).

Rejected: holding the sealing lock during the fetch (the lock would wait on a source, against
Q-01); sealing the fetched records without the dataset's transforms (two paths for one dataset).

### 5. Readiness is declared on the flow, kept per period and split value

A flow declares what it waits for in code: `fc.Flow(..., when_ready=fc.Ready([orders,
fc.Delivered(lines, route="warehouse")], period="day", time_zone="Europe/Berlin", split="shop",
quiet=timedelta(minutes=10)))`. `period` is `"hour"` or `"day"`; `split` must be a partition
field of every dataset named; `quiet` is for datasets fed by events. A flow that waits has no
schedule. The catalog keeps it as the flow's `ready` item, so it is checked at install against the
catalog (R2.20) and the readiness of a dataset of another package follows its stable id.

`fcon.readiness_period` holds one row per flow, period start and split value (`''` when the flow
has no split), made the first time it is checked: its end, its state (`waiting`, `ready`,
`fired`, `late`, `warned`, `ignored`; round 3's table), whether it is closed (a flag, round 3),
what it waits for (a short JSON list the commands show), its firing number (1 or 2), its tries
(a failed or cancelled firing run puts it back to ready, issue 42 round 2), the run of its last
firing and when it fired.

### 6. Checking readiness: the leader's tick, from what the hub already records

On each tick (every 5 s) the leader checks every flow that waits and is in the code: the
periods that data read or pushed in the last 7 days falls in (the periods overlapping a slice of
a dataset it waits for whose `last_read_at` is that recent, and, for a dataset fed by events, the
periods holding the time of an event stored that recently), plus every period row not yet fired.
Each is checked for each split value found in the slices of the datasets it waits for, in any
period (a new value starts waiting, round 2). Old data read again today is checked again, however
old its period. A slice not cut by time (read by change stamp, unsplit) can't say which periods
it holds: it gives the period holding its last read, less the look-back, and the one before. A dataset is
*read through* a period for a split value when:

- **read by change stamp** (`Cursor`): the dataset's last sealed read started at or after the
  period's end plus its look-back (point 11), and it has a slice of that value overlapping the
  period; for a dataset read from a table of slices, every slice of that value whose row is still
  in the table was read starting at or after the period's end plus its look-back (a row not read
yet counts as not read), and a read
  task's seal keeps its start on its own slice even when it finds nothing (review round 2);
- **read whole** (`Full`, or a table of slices): every slice of that value overlapping the
  period has a sealed read that started at or after the period's end, and there is at least one;
- **fed by events**: the period has ended, it holds at least one event of that value (by the
  event's own time, else the time it was stored), no event of the dataset arrived for `quiet`, and
  none waits or failed (round 2, round 3);
- or the period is **closed** (R3.19; round 2: a value with no data is ready only once closed).

"A sealed read started" is kept as two new columns, `fcon.dataset_progress.last_read_at` and
`fcon.partition.last_read_at`, written by a read's last seal on every slice it sealed, version
stored or not (a seal partway through a changes-only read writes none): a read that finds
nothing new still proves the slice was read through (a version with no change is not stored).
A slice's last read never moves back, as the dataset's never does. A seal that found nothing
writes its slices before the dataset's progress, the lock order of a seal that stores a version.
The sealed version keeps the read's start, not its first record's time. *Delivered through* to a
route adds: the route is in the code and switched on, and no delivery of those slices to that route is waiting,
applying, failed or held. Lateness is judged by a read's start time (round 2), so an operator's
own close causes no late firing.

The result is stored per period and split value; a period whose flow is switched off stays
`waiting`, saying why (round 3), as does one whose flow is paused (`paused-until`), until the
pause ends (closing does not waive it), and so does one whose split value is not a row of the flow's
table of slices (review round 3). The tick is the "periodic sweep" of point 11; with a tick every
5 s it also stands for "re-checked when a version is sealed or a delivery applied", without a
second path.

Rejected: checking in the seal and apply transactions (a lock on every readiness row in the hot
path of every seal); explicit marks only (point 11's rejection).

### 7. Firing exactly once: the run's key and the period's move in one transaction

A ready period fires, in one transaction checking the leader's term (issue 44): the period moved
to `fired` at the row version read; a run added with `started_by = 'readiness'` and the start key
`<period start>|<split value>|<firing>|<try>`, unique by the run's existing index
(`insert_engine_work`, `ON CONFLICT DO NOTHING`, convention 13); its plan task added, the flow's row locked first, as a start by hand locks it, then waiting for
its predecessor when a run of the flow is still going (overlap queues readiness runs, never skips
them, issue 42 round 1 fix 6). A flow of a table of slices split by its table's field gets the
run's slice. Once the flow is locked, the firing reads the flow again: switched off or at another package
version, it writes nothing and the next tick decides (review round 3). A process killed before
the commit leaves nothing; after it, the next tick finds the
period fired (HC-16).

The dataset's `readiness-interval` is R3.19's "not more often than": a ready period of a flow
whose last firing is younger than the longest interval among the datasets it waits for stays
`ready`, saying so. A firing's run that fails or is cancelled puts its period back to `ready`
with `tries + 1`, so it fires again with a new key; such a period is checked after the periods
that have not failed, and those trying again take turns, the one fired longest ago first, so a
run that keeps failing never holds the others back by the interval.

**Late data** (point 11, round 2): a fired period with a version sealed for it whose read started
after the firing (for a dataset fed by events, an event whose own time, else the time it was
stored, falls in the period, sealed after the firing) moves to `late`, then as the late dataset's
`late-data` says: `run-again` fires once more (firing 2, never a third: a period at firing 2
stays fired), `warn` moves to `warned` with a warning in the log, `ignore` to `ignored`. A lost
or expired version never takes a period back (round 3). Only a version of a slice cut by time, or an event by its own time, is placed in a
period, so only those make it late. A period put back to ready fires at the next tick; a late
period fires once more when what it waits for is through again (deliveries, quiet time, waiting
events), as a period not yet fired does, and stays `late`, saying why, until then. A closed late
period fires anyway.

### 8. An operator closes a period, and lists the periods

`fcon readiness <flow>` lists a flow's periods with their state and what each waits for;
`fcon readiness close <flow> <period start> [--split <value>] --reason <why>` closes one (R8.4),
through the store's update with its audit record and reason, making the row if it is not there
yet (a close racing the check that makes the same row updates the check's row). Closing waives
the data waited for, but not the split value being a row of the flow's table of slices. Both are local commands on the environment's database, like `fcon settings`, as the
operator's pages are later issues'.

### 9. Retention: moved to issue 126

Emptying old days of record blocks, destinations' answers and the inbox, and deleting old task
log lines, moved to issue 126 with ADR 0039 (owner, 18-Dec-2026). Until then nothing expires;
the keeping times `keep-records`, `keep-events`, `keep-answers`, `keep-logs`, `keep-versions` and
`keep-deliveries` default to 180 days, so the value in force is already the one retention will
read. The inbox is split by day so that it can be emptied whole days at a time.

### 10. The developer's stand-in, and HC-04

`fcon data push <dataset> <file>` reads JSON lines (`{"id": "evt-1", "record": {...}}` for a full
event, `{"id": "evt-2", "key": "1001"}` for a trigger, with optional `sequence`, `time`,
`source`, `type`, `deleted`) and stores them through `store_events`, printing how many were
taken and repeated; a worker and a server (for the day's run's close and readiness) do the rest.
HC-04 is already met by look-back reads and fingerprints (issue 35); its scenario proves it on
workers.

## Tables

| Table | Kind | Key and main columns |
|---|---|---|
| `fcon.inbox_event` | rows change; split by day | `(tenant_id, id, created_at)`; dataset, partition, kind, key, sequence, payload, envelope, state, claim token and expiry, tries, not before, version |
| `fcon.inbox_event_id` | rows change | `(tenant_id, dataset_id, event_id)`; repeats |
| `fcon.readiness_period` | rows change | `(tenant_id, id)`, unique `(tenant_id, flow_id, starts_at, split_value)`; ends_at, state, is_closed, waiting_for, firing, tries, run_id, fired_at |
| `fcon.inbox_key` | rows change | `(tenant_id, dataset_id, key)`; newest sequence, newest event time |
| `fcon.task` | new column | `is_hosted boolean NOT NULL DEFAULT false` |
| `fcon.dataset_progress`, `fcon.partition` | new column | `last_read_at timestamptz` |

Every table carries the tenant and its stamps (conventions 11, 12); every reference is indexed
and led by `tenant_id` (convention 14). The inbox rows and the periods are the engine's own work,
written without an audit record (ADR 0030), as the seal's bulk rows are (ADR 0022); an operator's
close is audited. The claim of events and the checks of readiness read one tenant at a time.

## How it is undone

The migration only adds (convention 15): the previous release ignores the new tables and
columns. Rolling back while hosted seal tasks are queued lets an old worker take them as batch
seals, which find no read and end done: the events stay waiting in the inbox, and the new
release's sweeper adds their tasks again.

## Threats

- **A source sending too much or too large** (a compromised outside system): each event's id, key
  and payload are capped at the edge (decision 2); a burst only grows the inbox, sealed `SEAL_AT`
  events at a time, and fairness between flows stays the claim's (issue 42). Proven by the size
  tests and HC-14.
- **A tenant reaching another's events or periods** (a signed-in user of another tenant): every
  statement runs in the task's or the operator's tenant; the event id is unique per tenant and
  dataset. Proven by tests per table that another tenant's rows are never read or written.
- **A replayed event taken twice**: decision 1's taken-once row. Proven by the repeat tests.
- **An operator closing a period to start a flow early** (a user with less permission): closing
  is the operator's right and audited with who and why. Proven by the audit test.
- **Secrets and personal data in logs**: an event seal's set-aside warning names the task and a
  count, never a key or a reason (those are in the set-aside record); log lines name counts,
  slices and event ids, never a
  payload or a key's record. Proven by a log test.
