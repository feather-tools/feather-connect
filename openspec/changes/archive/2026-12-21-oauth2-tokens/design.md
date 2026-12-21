## Context

A connector package (#118, ADR 0041) declares its connection as a `Settings` class; each side of
the connection (read, write) gets its own values, and a task's host is handed only its side's
plain settings and secrets (`connections/for_tasks.py`), which the host's `Settings.resolve()`
requires in full. A connector calls web APIs through `ctx.http` (`boundary/web.py`). Nothing
signs in on the connector's behalf, so an OAuth2 connector would have to hold its client secret
and refresh token and ask for a token in every task.

This change builds issue 88's agreed design (owner, 20-Dec-2026): points 1 to 6 and the
amendments A1 to A16, B1 to B9 and C1 to C8, which win over the points they amend. ADR 0044
holds the lasting choice (a shared token table, the worker signing in), accepted (the owner,
21-Dec-2026); this file holds the technical design inside it.

A4, as agreed (the owner, 21-Dec-2026, on issue 88): a rotated refresh token is dropped only when
the operator replaces the refresh token secret, or when a package version that signs in by the
refresh-token grant finds it was given under another grant. A version that signs in by client
credentials never uses a refresh token, so it keeps the one the system last gave; refresh token,
then client credentials, then refresh token again keeps the system's latest (`refresh_grant`).

```mermaid
flowchart LR
    pkg["connector package<br/>sign_in=OAuth2(...)"] -- "recorded, checked" --> cat[("catalog")]
    subgraph worker["worker (trusted)"]
        svc["token service<br/>claim, refresh, mark stale"]
        cli["OAuth2 client<br/>https, no redirects, bounded"]
    end
    svc <--> tok[("fcon.connection_token<br/>one row per tenant, connection, side")]
    svc --> cli -- "client secret / refresh token" --> tu["system's token address"]
    worker -- "access_token only" --> host["package host<br/>ctx.http signed calls"]
    host -- "Authorization: scheme token<br/>base address only" --> api["system's API"]
    host -. "token-rejected" .-> worker
    ops["operator edits<br/>(page, fcon connections)"] -- "generation += 1,<br/>clears token or secrets" --> tok
```

## Goals / Non-Goals

**Goals:** the `OAuth2` declaration and its checks; the worker's OAuth2 client; the shared token
row with a fenced lease, a generation, a call budget and a pause; handing the host only the
access token; the kit's signed-in calls and `token-rejected`; the free rerun for reads,
deliveries and event seals; clearing on edits; the connection page's Sign-in line; the
self-check and local runs signing in the same way.

**Non-Goals:** the redirect flow; grants other than client credentials and refresh token; a
token renewed inside a running task; tokens lasting 5 minutes or less (refused, B9); the email
alert (#127).

## Decisions

### 1. One `sign_in=` on the package, applied to each side with that side's values

`ConnectorPackage(sign_in=OAuth2(grant=..., token_url=..., client_id=..., client_secret=...,
refresh_token=..., scope=None, client_auth="basic", auth_scheme="Bearer", base_url=...))`. Each
value names a field of the package's `connection` class; the read side signs in with
`read.<field>` values and the write side with `write.<field>`. `base_url` names the setting that
holds the side's base address, which B1 and B2 need. The kit refuses at construction a name the
class doesn't have, a client secret or refresh token that isn't a `Secret`, a refresh-token
grant without a refresh token, and a connection that declares `access_token`. The catalog
definition of every connector bound from the package carries the declaration as names only, and
its settings schema marks each sign-in field `x-fcon-sign-in`. Recording a package version checks
the declaration again (the code that made it is not trusted) and refuses it when another package
already recorded in the tenant uses one of its connections with a different declaration (A5),
comparing the declarations' canonical JSON.

Rejected: a declaration per side (`read=OAuth2(...), write=OAuth2(...)`): no system we connect
to signs its sides in differently, and it would double what the catalog compares. Rejected:
leaving the base address out and trusting the URLs the connector builds: B2 needs an origin the
operator set.

### 2. The token code lives in the server, never in the SDK

`fcon_server.connections.oauth2` is the token call; `fcon_server.connections.tokens` the shared
row. The worker, the self-check and the CLI use them (the CLI already depends on fcon-server).
The SDK gets only the declaration, the signed-in calls and the error. Rejected: the token call
in `fcon_sdk`: package code could import it, and the client secret would have a path into the
host.

### 3. The OAuth2 client

One function: `get_token(grant, values, *, allow_http) -> Issued | Refused | Passing`. It posts
the grant as a form to the token address, with the client authenticated in a basic header or in
the body (`client_auth`), the scope when given. It refuses a non-https address unless
`FCON_SIGN_IN_ALLOW_HTTP=true`, follows no redirect (a redirect is a refusal), times out after
10 s (the lease is 30 s, A3), and reads at most 64 KiB. A 200 with `access_token` and
`expires_in` is `Issued` (a new `refresh_token`, when given, comes with it); `expires_in` of 300
or less is `Refused("short_lived")`, the rotated refresh token still kept (B9, C8). A timeout,
429 or 5xx is `Passing`, with `Retry-After` when given (A12). Any 400 or 401 is `Refused`, its
code kept only if it is one of `invalid_grant`, `invalid_client`, `invalid_scope`,
`unauthorized_client`, `unsupported_grant_type`, `invalid_request`, otherwise `refused` (B8);
nothing else of the answer is kept. Each kept code is shown in the hub's own words
(`invalid_client`: "the client is not accepted"); `refused`, and so Zoho's `invalid_code`, is
"the system refused the sign-in".

### 4. The token row

`fcon.connection_token`, one row per `(tenant_id, connection, side)` (unique), key
`(tenant_id, id)`, conventions 11 to 14:

| Column | What it holds |
|---|---|
| `generation` | bumped by every operator edit of the side's sign-in (B5); a refresh's write lands only at the generation it read |
| `fingerprint` | hash of the side's effective sign-in settings and of the secret versions used (A5, C1) |
| `token_id`, `access_sealed`, `access_key_id`, `expires_at` | the current access token, sealed (ADR 0036), a new `token_id` per token |
| `stale_token_id` | the token a 401 marked stale (C2) |
| `refresh_sealed`, `refresh_key_id` | a rotated refresh token, sealed; null while the pasted one is in force |
| `refresh_hash`, `refresh_hash_key_id` | keyed hash of the effective refresh token; unique per tenant where not null (C3) |
| `refresh_grant` | the grant the rotated refresh token was given under: a package version signing in by the refresh-token grant drops one given under another, `refresh_hash` going back to the pasted refresh token's; a client-credentials version, which signs in with none, keeps it (A4, C3) |
| `lease_id`, `lease_until` | the refresh lease, a new id per claim (A3) |
| `next_attempt_at`, `backoff_s` | when the token address may next be called; the back-off for passing failures (B7) |
| `recent_calls` | the times of the last 5 token calls, reserved before each (B7, C6) |
| `failed_at`, `failure` | the last refusal: a code from decision 3, or `rejected`, `short_lived`, `address` |
| `paused_until`, `paused_token_id` | the 5-minute pause after a second rejection, tied to its token (A6, C4) |

Seals use ADR 0036's `Place` with the secret's name `<side>.#access` or `<side>.#refresh`; `#`
can't appear in a declared field's name, so a sealed token can't be moved into a secret's row or
between purposes (A10). The keyed hash is HMAC-SHA256 under a key derived from
`FCON_ENCRYPTION_KEY` ("fcon refresh token hash"). Lease moves and `recent_calls` are written as
engine moves, unaudited (ADR 0030); a new token, a failure, a pause and an operator's clearing
are audited with every secret masked.

Rejected: one row per token or a table of calls: more rows to fence and prune for no gain; a
fixed 10-minute window counter: it allows 10 calls across two windows, exactly Zoho's limit.

### 5. Getting a token for a task

Before a host starts, the worker asks the token service for the side's token:

1. Read the side's settings and secrets in one statement (C1), with the pinned definition's
   defaults. A sign-in secret whose saved addresses fingerprint differs from the effective token
   and base addresses, a missing client secret or refresh token, or a token address that isn't
   https (without the development setting) is a failed sign-in recorded on the row, before any
   call.
2. Insert the row `ON CONFLICT DO NOTHING` (A9).
3. A token with more than 5 minutes left, not stale, at the current fingerprint: use it.
4. A failure or a pause still in force: the task fails at once, lasting, with point 5's message.
5. Otherwise claim with one `UPDATE … WHERE` the generation is the one read, the lease is free or
   expired, `next_attempt_at` has passed and fewer than 5 of `recent_calls` are in the last 10
   minutes, all on `statement_timestamp()`; the claim appends to `recent_calls` (C6).
6. Claimed: commit, call the token address outside any transaction, then write the result
   `WHERE lease_id` and `generation` still hold (A3, C2); a superseded result is dropped, except
   that a rotated refresh token is still saved when the generation holds (A4). An `Issued` token
   and its rotated refresh token are one write.
7. Not claimed: use a token that is still good even under 5 minutes (A12); else poll for up to 3
   seconds, then reschedule the task at `next_attempt_at` (or 5 s), spending no try (C6).

A failed refresh whose outcome is lost (a crash after the call) leaves the lease to expire; the
next claim uses the stored refresh token, and a refusal then is a failed sign-in (A4).

### 6. The host gets only the access token

`task_values` leaves out every field marked `x-fcon-sign-in` and adds the secret `access_token`;
the host's `Settings.resolve()` doesn't require a sign-in field, and its redactor masks the
token like any secret (A1). The task request also carries `sign_in: {scheme, origin}`, the
origin taken from the side's effective base address. The same holds for reads, deliveries,
event fetches, self-checks and the test kit.

### 7. The kit's signed-in calls

`ctx.http.signed_in(method, url, ...)` adds `Authorization: <scheme> <token>`, refuses a URL
whose origin is not the side's base address or isn't https (unless the development setting),
and refuses a redirect to another origin. A 401 raises `TokenRejected`, which `ended()` turns
into the new outcome `token_rejected`; the supervisor's session accepts it only on a task whose
request carried a sign-in (A11). A connector bound from no OAuth2 package never sees it.
Rejected: the connector adding the header from the secret itself: neither the origin nor the
typed 401 could be enforced.

### 8. A rejected token's rerun

On `token_rejected` the worker marks the token stale `WHERE token_id` is the one it handed (no
refresh storm, C2), then requeues the task at once through the engine's retry path, spending no
try, and sets `task.sign_in_rerun_used` (B6). A delivery's attempt is recorded as usual, with its
number, but `is_chargeable = false`, and tries count only chargeable attempts (C5), so
`maybe_sent` still sees a partial send. An event seal ends before batch handling and hands its
events back untried (B4); a successor seal reads the pause from the row (C4). A second
`token_rejected` on a task whose rerun is used, after a newer token, fails it lasting ("the
system refused the sign-in: check the connection's client details") and pauses the side 5
minutes. The allowance is cleared when an operator retries the task.

### 9. Operator edits

In the transaction that changes a side's sign-in setting or secret (`connections/changing.py`):
bump `generation`, clear the access token, failure and pause. Replacing the refresh token or
changing the grant also clears the rotated refresh token and rewrites `refresh_hash`, whose
unique index refuses a refresh token already used by another side ("already used by the read
side of shop-pos", B3). Changing the token address or the base address also clears the side's
client secret and refresh token, audited with the reason "the address changed" (B1). Saving a
sign-in secret records the fingerprint of the effective addresses it was saved under (C1).

### 10. Local runs and the self-check

`fcon run` and `fcon data deliver` sign in through the same client in the CLI's process with the
project's local secrets, with no table and one token per run, and hand the connector only the
access token (C7). The self-check gets each side's token through the token service before the
host starts, skips a side that isn't set, reports each side's sign-in as its line, and compares
the two sides' client ids in the worker to warn (A14).

### 11. Tests

Inner tests run the client against a stub token address (a local HTTP server thread) and the
row's claims against the repo's Postgres. The acceptance scenarios use a test connector package
that signs in to the simulator's POS 1 (refresh token) and ERP 1 (client credentials), and a stub
token address in the suite for what the simulators don't do: a rotated refresh token, a busy
answer, short-lived tokens and tokens always turned down.

## Threats (security-baseline)

- An operator (who may edit connections) points the token address elsewhere to collect the
  secrets: changing it clears them, and a secret saved under other addresses is refused before
  any call (B1, C1); tested.
- A package's code reads the client secret or refresh token: the host is never handed them, and
  the token code isn't in the SDK (decisions 2, 6); tested by the acceptance scenario.
- A package or a redirect sends the access token to another server: signed-in calls go only to
  the base address's origin over https, redirects to another origin refused (decision 7); tested.
- A system's error text carries a secret into the page, log or audit: only allowlisted codes are
  kept (decision 3); tested with an echoing stub.
- A stalled worker overwrites a newer token, or two workers burn the refresh token's quota: the
  fenced lease, the generation and the shared budget (decisions 4, 5); tested with two claims.
- A tenant reads another tenant's token: every row and seal carries the tenant (convention 11).

Checklist: secrets never in a log, error, audit or response (masked, tested); timeouts and size
limits on every token call; audit of new tokens, failures and clearing; input (the declaration)
checked at load and at record; no new dependency.

## Risks / Trade-offs

- A failed sign-in fails deliveries lasting: once the secrets are fixed, an operator retries
  them by hand, as for any lasting error.
- Rotating `FCON_ENCRYPTION_KEY` changes the refresh-token hash key: a hash written under the
  previous key is rewritten at its next write, and until then a duplicate on another side could
  pass (level 3).
- The PR touches the worker's read, delivery and event-seal paths; #58 changes the event seals
  too, so this change is rebased on it before the build.

## Undoing it

The migration only adds a table and optional columns with defaults, so the previous version runs
against it. A package without `sign_in=` behaves as before.
