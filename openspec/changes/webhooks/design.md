## Context

Issue 37 built the inbox: `fcon_server.events.inbox.store_events` is the one way in, and
`fcon data push` its developer's stand-in. The SDK already declares `Events(secret=..., signature=...)`
and `Source.list_all()`, and the catalog writes both, but nothing uses them. Issue 49 (round 3's
ownership table, round 4) puts the signature check on the server, before the inbox write, within
the 200 ms answer, with the webhook secret opened by the server itself. Secrets belong to
connections (connection-secrets, ADR 0036), sealed under `FCON_ENCRYPTION_KEY`, which the server
already holds to seal them.

```mermaid
flowchart LR
    sender["Source's system<br/>(signs the body)"] -- "POST /hooks/&lt;dataset&gt;<br/>X-Fcon-Signature" --> gate["Gate<br/>/hooks/ open"]
    gate --> receiver["Receiver<br/>cap 1 MiB, one transaction"]
    receiver -- "dataset, scheme, secret name" --> catalog[("catalog")]
    receiver -- "sealed secret" --> secrets[("connection_secret")]
    receiver -- "verified: store_events" --> inbox[("inbox (#37)")]
    inbox --> seal["hosted seal task (#37)"]
    plan["plan of a scheduled run"] -- "read task" --> host["package host:<br/>list_all() / read()"]
    host -- "blocks, closed_through" --> worker["worker: seal"]
    worker -- "closed through T" --> closure[("dataset_closure")]
    closure --> readiness["readiness check"]
```

## Goals / Non-Goals

**Goals:** a receiver that keeps only signed events; the webhook secret set like any secret; a
source that closes a period; the scheduled full comparison of a pushed dataset.

**Non-Goals:** a rate limit per source (R10.6; a question for the owner on #58); signature
schemes other than `hmac-sha256`; closing a period for one split value only; database change
events (R3.15, M2).

## Decisions

### 1. The receiver's address is `/hooks/<dataset's full name>`, outside the API

`POST /hooks/shop-flows.orders`. The gate opens `/hooks/` as it opens `/api/`: the receiver checks
its own signature, and no session, cookie or form token is read. *Rejected:* a route under
`/api/v1/` (the API's token check would refuse a sender that holds a signing secret, not one of
our tokens); one address for every webhook with the dataset in the body (the body would have to be
read before the secret to check it with is known).

### 2. One scheme, `hmac-sha256`, over the exact body

The header `X-Fcon-Signature` holds `sha256=` and the hex HMAC-SHA256 of the request's raw bytes
under the secret; the receiver computes its own and compares with `hmac.compare_digest`. The code
names the scheme; `Events` refuses a scheme the SDK does not know (`unknown-signature`), so a typo
fails at `fcon check`, not at the first request. Schemes live in one table of names to checks,
so a second (a timestamped one, a vendor's header) is one entry. *Rejected:* a timestamped scheme
with a replay window as the only one (senders that sign the body alone could not use the hub;
replays are already harmless, decision 6); a header name set per dataset (an option nobody needs
yet).

### 3. The webhook secret is a secret of the source's connection

The catalog already writes `change.secret` by name. `fcon_server.connections.named` counts it as
a secret of the dataset's source's connection, so the connections list counts it, the operator
sets it on that connection's page and with `fcon connections set-secret`, sealed as any other.
The receiver opens it with the server's `FCON_ENCRYPTION_KEY`; it never goes to a host. `Events`
with a secret on a source that names no connection is refused when the catalog is written
(`webhook-without-connection`). *Rejected:* a table of webhook secrets of their own (a second
place, page and audit for secrets); a secret from the environment (no per-dataset value, a
restart per change).

### 4. One answer for every refusal before the signature is known good

An unknown dataset, one not fed by events, one whose code names no secret, a secret not set or
not openable, a missing or wrong signature: all answer `401 {"error": "not-signed"}`. The log line
(`fcon.webhooks`) names the reason, the dataset as asked and the request id. After a good
signature the answers say what is wrong: `400` naming the event by its place (#37's
`EventRefusedError`), `202 {"taken": n, "repeated": m}` on success. *Rejected:* `404` for an
unknown dataset (tells a stranger which datasets exist); `403` for a bad signature and `401` for a
missing one (the same stranger learns nothing more useful, and one answer is simpler to test).

### 5. The body is capped at 1 MiB before it is read whole; one transaction does the rest

The receiver reads the body in chunks and answers `413` as soon as it passes 1 MiB
(`LARGEST_REQUEST`), or at once when `Content-Length` says so. Then one short transaction reads
the dataset, its secret, checks the signature, parses the events and calls `store_events`, as
`system:webhook`, in the request's tenant. Parsing is #37's push format, one event object or a
list of them, moved from `fcon_cli.pushing` to `fcon_server.events.envelope` so both read events
the same way. *Rejected:* a read transaction, then a second to store (two round trips inside the
200 ms for no gain: the HMAC takes microseconds); parsing before the signature check (a stranger's
JSON would be parsed).

### 6. Replays are harmless rather than refused

An event id is taken once per dataset for its `keep-events` (#37), and a record's older event never
overwrites a newer one (#37's order rule), so sending a captured request again changes nothing.
R10.6's "protection against replays" is met by that. *Rejected:* a timestamp and a 5-minute window
(decision 2's reason; can be added as a scheme).

### 7. A source closes a period with `Block(closed_through=...)`, kept per dataset when its version seals

`closed_through` is an aware `datetime`: no more data with a time before it will come. The host
passes it on in the block frame; the worker keeps the latest of the read and, in the seal
transaction, raises the dataset's row in `fcon.dataset_closure` (`tenant_id`, `dataset_id`,
`closed_through`, the audit columns, one row per dataset, only ever moved forward, written through
the store's helpers). The readiness check reads it: a dataset is read through a period that ends at
or before it. Works for `read()` and `fetch()` blocks; a `list_all()` comparison passes none on, because it runs one read per slice and the first slice to seal would close the whole dataset (Codex round 2). *Rejected:* closing the
flows' periods directly (a period is the flow's, and a flow may wait for other datasets too);
a column on the catalog entry (the catalog is the code's, this is the data's); closing per split
value (needs the split field on the block; not asked for yet).

### 8. The scheduled comparison of a pushed dataset is an ordinary complete read through `list_all()`

A plan makes read tasks for a pushed dataset when its source implements `list_all` and its flow
has a schedule, one per slice; the host calls `list_all()` and keeps the slice's own records, and
the read counts as complete, so records no longer listed become deletes, as
for `Full()` (no delete cap is applied yet: the mass-delete guard is #103). Events keep coming meanwhile; the sealing lock orders the two. *Rejected:* a task
kind of its own (the engine keeps four, ADR 0038); one call of `list_all()` for every slice at
once (the read and its seal are per slice).

## The owner's answers (20-Dec-2026)

The owner accepted the seven recommended answers posted on issue 58 (relayed by the manager
session): (1) a dataset with no webhook secret takes no webhook; (2) one scheme, `hmac-sha256`,
in `X-Fcon-Signature: sha256=<hex>`; (3) replays are made harmless by the inbox, with no timestamp
window; (4) no rate limit per source in this build, R10.6 stays Partial; (5) the webhook secret is
a secret of the dataset source's connection (ADR 0043, still proposed until accepted on its own);
(6) `closed_through` closes the whole dataset, not one split value; (7) a request is at most
1 MiB. The owner also agreed to an adversarial review of the receiver and the signature check.

**Question 8, recommended and built, awaiting the owner** (posted on issue 58 by the adversarial
review): two datasets on one connection can't share a webhook secret, since a body signed for one
would be taken by the other. The SDK's catalog and the server's recording refuse it
(`shared-webhook-secret`), across the tenant's packages; a version recorded already stays
recorded already.

## Threats (security-baseline)

| Threat | Answer |
|---|---|
| A stranger sends events | HMAC-SHA256 over the exact body with a secret only the sender and the hub hold; nothing is parsed or stored before the check |
| Guessing the signature by timing | `hmac.compare_digest` |
| Learning which datasets exist | one `401` for every refusal before a good signature (decision 4) |
| Exhausting memory or the database | the 1 MiB cap before reading on; #37's limits per event; one short transaction |
| Many requests | not handled here: Caddy in front, and a question for the owner (R10.6's rate limit) |
| Replaying a captured request | harmless (decision 6); not into another dataset, since no two share a secret (question 8); rotate the secret when a webhook moves to another dataset (runbook) |
| A sender's own `Origin` header | `/hooks/` skips the gate's foreign-Origin check: it carries no cookie, its signature is its check |
| The secret leaking | sealed at rest; opened in the server only for the check; never logged, never in an answer, never given to a host, even once its dataset is retired or the secret renamed; the log names the dataset and reason only |
| A payload in the log | log lines carry counts, the dataset and the reason, never a key, payload or signature |

Checklist: input checked at the edge (#37's rules, after the signature); no secret in logs,
answers or errors; refusals logged with the request id; no new dependency.

## Risks / Trade-offs

- [The server process opens a secret] → it already holds the key to seal secrets; only the webhook
  secret is opened, by name, for the dataset asked.
- [A comparison read and an event of the same record race] → the sealing lock orders them; a
  listed record older than an event already kept can overwrite it once, until the next event or
  comparison. Recorded as deliberately not handled.
- [`list_all()` is called once per slice] → trigger datasets have few hash slices; noted.

## Migration Plan

One migration that only adds: `fcon.dataset_closure`, and the optional column
`fcon.version.closed_through`, where a read keeps its latest closing word until its seal (read and
seal are separate tasks, possibly on different workers). Undoing: the previous version ignores the
table; removing `Events(secret=...)` from the code closes a dataset's webhook.
