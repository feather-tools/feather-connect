## Why

Events are kept, taken once, fetched and sealed (issue 37), but only a developer can push them,
from the command line. The trial's price updates arrive by webhook, so the hub must receive
webhooks itself, and only those signed by the system that sends them. This change builds SDK 8
from the SDK design agreed in issue 49 (points 2 and 8, rounds 3 to 6; issue 58), with the
owner's addition of 17-Dec-2026: a source can say a period is closed (R3.19).

What people get: a system sends its events straight to the hub; the hub keeps each signed event
at once and answers within 200 ms, and refuses one whose signature is wrong, without storing it.
The webhook's secret is set by an operator like any other secret and never shown. A flow waiting
for a day's data starts as soon as its source says the day is closed, without an operator. A
pushed dataset whose source can list every record is compared in full on its schedule, so a
record whose event was lost is caught.

## What Changes

- **The webhook receiver**: each dataset fed by events with a secret and a signature scheme has
  its own address on the server. A request there is checked against its signature, made with the
  secret over the request's exact body, before anything is stored; a request that fails is refused
  and nothing of it is kept. A signed request carries one event or a list of them, in the same
  shape `fcon data push` reads, and is stored through #37's inbox in one transaction.
- **One signature scheme**, `hmac-sha256` (an HMAC-SHA256 of the body in a header), checked in
  constant time; the code names it in `Events(secret=..., signature="hmac-sha256")`, and a scheme
  the hub does not know is refused when the code is checked.
- **The webhook's secret is a secret of the dataset source's connection**: the connection lists it,
  an operator sets it, and the server opens it to check signatures; every other secret still goes
  only to the package's host. Code with a webhook secret and no connection is refused.
- **A source closes a period**: `Block(..., closed_through=...)` says no more data will come
  through that time. Once the block's version is sealed, the dataset counts as read through every
  period that ends by then. **Changes the SDK's public surface** (a new optional field; nothing
  existing breaks).
- **The scheduled full comparison of a pushed dataset**: when its source has `list_all()` and its
  flow a schedule, the scheduled run reads every record through `list_all()` as a complete read,
  so records no longer listed become deletes, as for any complete read (the mass-delete guard comes with #103).
- ADR 0043, accepted by the owner (20-Dec-2026): webhooks verified on the server with the connection's secret.

## Capabilities

### New Capabilities

- `webhooks`: a source's system sends its events to the hub's address for the dataset; signed
  events are kept at once, anything else is refused and kept nowhere.

### Modified Capabilities

- `events-and-readiness`: a source can say a period is closed; a pushed dataset whose source
  lists every record is compared in full on its schedule; the Purpose no longer says events come
  only from the command line.
- `connections`: a webhook's secret is listed and set as one of its connection's secrets.

## How we will know it is broken

- **Logs** (with the tenant and the request id, never a payload, a key, a signature or a secret):
  each webhook request taken, with its dataset and the counts taken and repeated; each refused,
  with its dataset as asked and the reason (no such webhook, no secret set, bad signature, too
  large, an event refused). Each period a source closed, with its dataset and the time.
- **Measures:** the receiver's answers by status and their time, read from the access log; the
  inbox's own measures (#37) show what waits.
- **Alerts:** none new. A run of refusals is an operator's question about the sender, answered from
  the log; `docs/runbook.md` gets an entry for "webhooks refused".

## Impact

- `fcon-sdk`: `Block.closed_through`; `Events` checks its scheme; the host reads with `list_all()`
  for a pushed dataset's scheduled read, and passes `closed_through` on.
- `fcon-server`: a receiver route outside the API's token check, opened by the gate; reading and
  opening the webhook's secret; recording a dataset's closed-through time when a version seals;
  readiness reading it; plans making reads for a pushed dataset with `list_all()`.
- `fcon-cli`: `fcon data push` reads events through the shared parser the receiver uses.
- A migration that only adds: the closed-through time of a dataset.
- Size: over the soft limit of 600 changed lines, because the receiver, the closing source and the
  full comparison are one issue on the phase-1 critical path.
