## Context

Issue 164's design was agreed point by point on 25-Dec-2026 and split into four parts. This change is part
three, issue 208. It builds on 205, where manual work is claimed first (ADR 0056), and on 206, where tickets
order two reads (ADR 0053) and only the source's answer deletes a record (ADR 0055). Point 4 holds what an
operator sees: at most 100 ids, the answers "changed and sent", "no change" and "not found", and a force push
with a reason. A force push goes to every route unless some are unticked, keeps each route's approval rules,
and leaves a paused route paused.

A pushed dataset whose source fetches by key already has the whole path after the read. Its events name a
record. The event seal fetches the records, tickets order the answers, the seal notes every answer, and each
route delivers the versions in order. A sync by id adds a way in and a way to see the answers; a force push
adds one kind of delivery.

```mermaid
flowchart LR
  op["Operator: page, command or API"] -->|ids, force, routes, reason| req[("sync request")]
  req -->|one manual event per id, in its slice| inbox[("inbox")]
  inbox -->|"event seal, trigger manual: fetch by key"| host["package host"]
  host --> seal["Seal: tickets, deletes from the source's answer"]
  seal -->|each event's answer| inbox
  seal -->|changed or deleted: live delivery to every route that is on| routes["each route, in order, through its approval rules"]
  seal -->|unchanged, force push: forced delivery to the routes ticked| routes
```

## Goals / Non-Goals

**Goals:** sync by id and force push on the dashboard, the command line and the API; an answer for each id;
the newest version still wins; the one sorting function for issue 207.

**Non-Goals:** polled datasets (#207); full comparison now and the SAP feed (#227); a dataset read from a
table of slices, where a sync would have to name the slice (#207).

## Decisions

### 1. For now, only datasets that take events and fetch by key

A sync by id is offered on a dataset fed by events whose source in force fetches by key. A polled dataset
whose source fetches gets it from #207.

*Rejected:* every dataset whose source fetches. A poll and a fetch of one record would then overlap, and
today such a dataset neither notes the tickets of an unchanged answer nor asks again when unsure (206,
decisions 3 and 4: "read in one way only until #207"). A price going 10, 12, 10 could end at 12. Opening
that is #207's work. The scope went to the owner through the manager; until they answer, the PR lists it
under "For the owner".

### 2. A sync goes through the inbox, as manual events (ADR 0060)

The sync is stored as a request: the dataset, the ids in order, the force push with its reason and routes,
and who asked. That write is audited, so the audit log keeps who asked for which ids. Each id becomes a
trigger event naming its record, in its slice, linked to the request. Its event id is made from the
request's, so it is taken once. The slice's seal task gets the trigger `manual` and starts now. In the slice,
manual events are claimed before the others. From there, it is the event seal of today: fetch, tickets, seal,
deliveries. Deliveries borrow the task's trigger, so they go first too (ADR 0056, point 5).

When the slice has a queued seal task already, the event seal of a webhook, that task is raised to `manual`
and brought forward. A task can only have one trigger, and the one open seal per slice is kept (206,
decision 5).

*Rejected:* a task of its own that fetches and seals. That would be a second pipeline beside the event seal,
with its own tickets, deletes and retries to keep right. Point 1 of the design rejects that: the ids go into
the same inbox.

### 3. Each event keeps its answer, written when it is marked done

When the seal marks an event done, the same statement writes its answer from the record's state, which the
seal has just settled:

| What the seal found | The answer |
|---|---|
| The record changed in this seal's version and is present | `changed` |
| It changed in this version and is gone: the source said so | `deleted` |
| The hub holds it, unchanged; or it holds a newer copy, which won | `unchanged` |
| The hub holds no present copy | `not_found` |

An event set aside has no answer; its set-aside reason is shown. One still waiting is shown as waiting, with
why: its next try, or a flow that is off. Routes are named from the deliveries of the event's version, and
from the forced deliveries of its key.

*Rejected:* working the answers out when the page is read, from the record's state. A later change would then
rewrite an earlier answer, and "deleted" can't be told from "never there". *Rejected too:* a row for each id,
updated with an audit record. That writes a hundred audit records per sync, which the inbox, written
set-based, never does (ADR 0038).

### 4. A force push is a delivery of its own (ADR 0060)

In the seal's transaction, for each event of a force push that the seal answered `unchanged`, the hub makes
one **forced** delivery for each ticked route that is on, and for each slice. It lists its keys. When it is
sent, each key's copy is read from the version that last changed the record, so it is the newest copy the hub
holds at that moment. A record deleted meanwhile is left out. A forced delivery goes through the approval
rules like any other. It waits on a paused route, and it is sent in its route's slice order. Its commit is the
slice's last commit, so it goes after the deliveries already made there. Each change carries its own
record's commit, so the guard that leaves out what a route already holds newer leaves it out too. A record
that changed is sent to every route by the version's live delivery, even when some routes were unticked: a
change reaches every route.

*Rejected:* a replay of the record's version. That sends the whole version, perhaps a nightly comparison of
a million records, to the route. *Rejected too:* sealing the unchanged record into a new version. That makes
a version where nothing changed, and sends it to every route, unticked ones included.

### 5. One sync per form, however often it is sent

The form carries the sync's id, made when the page is drawn. Storing a request whose id exists already
stores nothing, and the page goes to that sync's answers. A program may give the id itself, and get the same.
A sync whose id names another dataset is refused.

*Rejected:* only the browser's busy button (`fcon.js`). Reloading the page after the POST, or a page that
runs no script, would make a second sync.

### 6. The command waits for the answers, for two minutes at most

`fcon datasets refresh` sends the sync through the API, then asks for its answers every second until every
id has one. After two minutes it prints what it has, says which ids still wait, and gives the answers page's
address (convention 19). `--force` with `--reason` and `--route`, given once per route, makes a force push;
without `--route`, every route is used.

*Rejected:* answering at once with the sync's id. The operator would then have to ask again by hand.

### 7. One function says which slice a record belongs to

`slice_of(scheme, key, record=None)` takes the slice from the record's own values when it has the record:
the key's hash bucket, a field's value, a day or a month. Without the record, it gives the slice only when
the key decides it: no split, or the key's hash. Otherwise it raises an error saying the record is needed.
Storing events, a read's keys and the host all use it. Issue 207 sorts its single read with it.

*Rejected:* keeping `slice_values(scheme, {}, key)` wherever only the key is known. For a split by a field,
that fails with a message about a missing field, far from the reason.

## Where this meets the newest-version rule (Q-19)

- **A slow comparison and a sync of the same record.** The sync's fetch is a read of the way `fetch`, with
  its tickets. The seal sorts it against the comparison as 206 does: the later question wins, and a copy the
  hub isn't sure of is asked for again.
- **A force push racing a normal send.** The forced copy is the newest the hub holds when it is sent. It
  carries its own commit, and a route that holds a newer one leaves it out (`held_newer`). The live delivery
  of a newer version is sent in order like any other.
- **Deletes.** Only the source's answer to the fetch deletes (ADR 0055, convention 21). The sync adds no other
  way.

Fault tests, against a real Postgres, using the harness of 206: a sync whose fetch overlaps a comparison
that saw other content; a force push of commit 5 while the route holds 6; a force push sent after the record
changed; a sync of a record the source fails on, which is set aside, never deleted.

## Data

One migration that only adds:

- `fcon.sync_request`: a sync. It holds the dataset, the ids in order, whether it is a force push, and the
  reason. Its rows never change, so it has `created_at` and `created_by` only. The routes ticked are in
  `fcon.sync_route`, one row per route.
- `fcon.inbox_event`: `sync_request_id`, optional and indexed, and `outcome`, optional text with a `CHECK`.
- `fcon.delivery`: the kind `forced`. The `CHECK` is replaced by a wider one, as the approval gate's
  migration did for `kept`. The keys of a forced delivery are in `fcon.forced_record`.

All of these rows, except the inbox's, are written through the store's helpers, with their audit records.
A forced delivery holds at most 100 keys.

## Risks / Trade-offs

- [An answer waits for the flow] → when no flow reading the dataset is on, the events wait, as a webhook's
  do. The answers page says so, and the command stops after two minutes.
- [A sync over a dataset with a webhook seal queued] → that seal becomes manual, and its webhook events go
  first with the sync. That is at most one seal's worth of events.
- [The forced copy is read when it is sent] → a record whose version has expired can't be sent. The delivery
  fails, saying so, as a released record's does today.

## Threats (security-baseline)

- **Input:** each id is 1 to 200 characters with no NUL, at most 100 of them, and duplicates are dropped in
  order. The reason is checked by the existing helper: at most 500 characters, no control characters. The
  routes must be the dataset's own. A sync id must be a UUID, and it is checked against the dataset and the
  tenant.
- **Rights:** a new right, to sync records, for operators and administrators. It is checked by the service
  on the page, the API and the command alike. A refusal is audited.
- **Tenant:** taken from the request's context only (convention 11). The answers page reads the tenant's
  rows only.
- **Forms:** the CSRF token as on every form. No inline script, no `style=""`.
- **Logs:** counts and the request id, never an id or a record.

## Migration Plan

The migration only adds. **Undoing it:** let the forced deliveries finish, or cancel them, then put the
previous version back. It never makes a forced delivery, and it seals the waiting manual events as ordinary
trigger events. It ignores the new columns.
