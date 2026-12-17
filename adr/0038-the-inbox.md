# 0038. Events wait in an inbox split by day, taken once in a table of their own, sealed by their slice's seal task in a host

- Status: proposed
- Date: 2026-12-17
- Decision-makers: the project owner
- Decided in: issue #37 (issue #31 points 1, 8 and 12, rounds 1 to 3; issue #42 rounds 1 to 3)

## Context and Problem Statement

Events pushed to the hub must be kept within 200 ms (Q-18), taken once however often a source
sends them, sealed every few seconds into ordinary versions, and, for a trigger event, fetched
from the source first, in the package's host, without the sealing lock waiting on the source.
They must expire a day at a time like the other bulky tables (point 10).

## Considered Options

- An inbox table split by day, a small table of taken event ids with `ON CONFLICT DO NOTHING`,
  and the slice's seal task, marked as running in a host, that claims, fetches and seals.
- One inbox table with a unique index on the event id, not split by day.
- A fifth task kind for event seals.

## Decision Outcome

Chosen option: the first. `fcon.inbox_event` is split by day on `created_at`; `fcon.inbox_event_id`
keeps `(tenant_id, dataset_id, event_id)` once and counts repeats, because Postgres cannot keep a
unique key across day partitions. Storing an event adds, in the same transaction, the slice's seal
task in its flow's day's run, due a few seconds later or at once when many wait. A new column
`fcon.task.is_hosted` makes that seal task claimable only by a worker hosting its package, which
runs the dataset's transforms and the fetch in the host and seals in one transaction that also
marks the events done.

### Consequences

- Good, because events and batches share one sealing, one ledger and one delivery path.
- Good, because the inbox expires by emptying days, and the taken-once rows expire on their own.
- Bad, because an event id is remembered only for the dataset's `keep-events`; a repeat sent later
  is taken again (and left out by its fingerprint when unchanged).
- Bad, because a seal task now has two ways of running, told apart by a column.
- Rejected: a unique index on the inbox (no day partitions, so expiry deletes rows and bloats);
  a fifth task kind (the engine keeps four, and its CHECK would have to be replaced, not added to).
