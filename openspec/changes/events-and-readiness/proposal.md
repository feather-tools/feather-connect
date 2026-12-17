## Why

Batches are read, sealed and delivered (issues 35, 36, 82), but nothing yet takes data pushed in
as events, nothing starts a flow when the data it needs is complete, and nothing is ever
removed, so the disk grows without end. This change builds the last part of the data model agreed
in issue 31 (points 1, 10, 11 and 12, with review rounds 1 to 3): events, readiness and
retention (issue 37). The webhook receiver (issue 58) stores its events through it.

What people get: an event is kept the moment it arrives, taken once however often the source
sends it, and delivered through the same path as every batch, a few seconds later; an event that
only names a record makes the hub fetch the record as it is now, once however many events named
it, and waits, never lost, while the source is down. A flow can wait until its data is complete
for a period (a day, an hour), split by a field such as the shop, and is then started exactly
once; data arriving after that is run again once, warned about or ignored, as the operator
chooses. Old data expires by whole days, and never while a route, a hold or a set-aside record
still needs it.

## What Changes

- **The inbox**: each pushed event is stored at once, with its kind (the record itself, or a
  trigger naming it), its key and the source's own sequence and envelope fields; an event id
  already taken for the dataset is stored once and counted. Storing an event makes sure its
  slice has a seal task in the flow's day's run.
- **Sealing events**: the seal task of a pushed slice claims its waiting events row by row, runs
  them through the package's host (the dataset's transforms and shape check, or, for trigger
  events, a fetch of each key's current record, once per key), and seals what came back as one
  version, delivered like any other. A few seconds after the first event, or at once when many
  are waiting. A key the fetch could not answer waits and is tried again later, set aside as
  "fetch failed" after the dataset's tries; "not found" is a delete.
- **A developer's stand-in for a webhook**, `fcon data push`, until issue 58 receives them.
- **Readiness**: a flow declares in code what it waits for (`fc.Ready`): datasets read through a
  period, or delivered through it to a named route, the period and its time zone, and an
  optional split field and quiet time. The scheduler's leader checks every flow that waits,
  stores each period's state (waiting, ready, fired, late, warned, ignored) with what it waits
  for, and fires a run once per period and split value, in the transaction that records the
  firing. Late data fires a second run once, or is warned about or ignored (the dataset's
  `late-data`). An operator lists the periods and closes one by hand (`fcon readiness`).
- **Retention**: the tables split by day (record blocks, destinations' answers, the inbox) are
  emptied a whole day at a time once nothing in that day is still needed; versions whose records
  expire stay, marked expired. Old task log lines are deleted in bulk. `fcon db upgrade` drops
  the empty past days.
- A look-back read already takes a late row once (HC-04); a scenario now proves it.
- ADRs 0038 and 0039, proposed.

## Capabilities

### New Capabilities

- `events-and-readiness`: events pushed in are taken once, sealed and delivered, or fetched
  first; flows wait for complete data and start once per period; late data is handled as the
  operator chooses.

### Modified Capabilities

- `stored-data`: a row read again inside the look-back is taken once; stored data expires by
  whole days, never while a route, a hold or a set-aside record still needs it.

## How we will know it is broken

- **Logs** (with the tenant and the task or run id, never a record's content or an event's
  payload): each batch of events sealed, with its slice, events taken, keys fetched, failed and
  set aside; each repeat of an event id; each period that becomes ready, fires (with its run),
  turns late, is warned about or ignored; each period closed by hand, by whom; each day emptied
  and each version marked expired; a version kept past its keeping time because a route has not
  taken it.
- **Measures:** the inbox's waiting events per dataset and the age of its oldest (shown by
  `fcon readiness` and the logs); the time from an event stored to its version sealed is in the
  seal's log line.
- **Alerts:** none yet; the alert rules are R11.2 (M1.1). The runbook gets entries for events
  piling up in the inbox, a period stuck waiting, and data kept past its time by a stuck route.

## Impact

- Code: `fcon_server.events` (new: the inbox, sealing events, readiness, retention),
  `fcon_server.worker` (the seal task of a pushed slice runs in a host), `fcon_server.engine`
  (the claim of a hosted seal task; the leader's tick checks readiness and runs retention),
  `fcon_server.store.migrate` (the inbox's days, emptying days, dropping empty past days),
  `fcon_sdk` (`fc.Ready`, the catalog's readiness item, the host's events and fetch),
  `fcon_cli` (`fcon data push`, `fcon readiness`).
- Database: one expand-only migration: the inbox and its taken-once table, readiness periods,
  and a task column saying a seal runs in a host.
- Docs: `adr/0038`, `adr/0039`, `docs/architecture.md` (events, readiness, retention),
  `docs/runbook.md`, `docs/requirements.md` § 7 (convention 18).
- Not in this change (the owner's answers on issue 37, 17-Dec-2026): shape-change holds (R3.14,
  HC-12; issue 116); connection hours' half of HC-21 (issue 96); trimming version and delivery
  rows after 400 and 180 days (issue 117); a source closing a period (issue 58); the webhook
  receiver (issue 58); a pushed dataset's scheduled full comparison.
