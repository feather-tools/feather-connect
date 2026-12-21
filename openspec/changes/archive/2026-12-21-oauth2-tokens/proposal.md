## Why

The first two connectors after Postgres, Zakya (#123) and SAP S4 CPI (#124), sign in with OAuth2:
a program trades its client details, or a refresh token, for an access token that lasts about an
hour. If every worker and every task asked for its own token, the other system would be asked
for many tokens an hour; Zoho gives a refresh token 10 tokens in 10 minutes and then refuses it.
This change (issue 88, R13.12, milestone M1) makes the hub get one token per connection side,
share it across workers and hosts, refresh it before it runs out, and keep the long-lived
sign-in secrets away from package code.

What people get. A developer declares, on a connector package, that its connection signs in
with OAuth2 and which of its settings and secrets are the token address, the client id, the
client secret and the refresh token. An operator sets those values as for any connection; the
connection's page then shows, for each side, until when the sign-in is good, or when and why it
failed. The work that uses the connection runs with a current token, never holds the client
secret or the refresh token, and gets one more try at once when the system turns its token
down. A refresh token the system replaces is kept. When the sign-in fails, the connection's work
stops at once, saying why and what to fix, without calling the system, and tries again at most
every 5 minutes.

## What Changes

- **The declaration** (#88 point 6, A1, A8, B1, B2): a connector package says
  `sign_in=OAuth2(grant=..., token_url=..., client_id=..., client_secret=..., refresh_token=...,
  scope=..., client_auth=..., auth_scheme=..., base_url=...)`, each value naming one of its
  connection's own settings or secrets. Two grants: client credentials and refresh token
  (point 1). The catalog checks it when the package is recorded, and refuses two packages that
  declare different sign-ins for one connection (A5). `access_token` is a reserved name a
  connection may not declare.
- **The worker signs in** (point 2, A2, A12, A13, B7, B8, B9): one small OAuth2 client in the
  worker calls the token address, over `https` only (plain `http` only with a development
  setting, for the simulators), following no redirect, with a timeout shorter than the lease,
  reading a bounded answer. It tells a temporary failure (timeout, 429, 5xx) from a refusal (400
  or 401), and keeps only a recognised OAuth error code.
- **The shared token** (point 3, A3, A4, A5, A9, A10, B3, B5, B7, C2, C3, C6): one row per tenant,
  connection and side in a new table, holding the access token and any rotated refresh token
  sealed under ADR 0036, the token's expiry, a fenced refresh lease, a configuration generation,
  the next time a token call may be made, the last calls made, and the failure or pause. One
  worker refreshes; the rest use the token while it has more than 5 minutes left, or wait a few
  seconds and are rescheduled without spending a try.
- **The host gets only the access token** (A1, C1, C7): the sign-in's settings and secrets stay
  in the worker; the host is handed the token as the secret `access_token`, for reads,
  deliveries, event fetches and self-checks; `fcon` local runs sign in the same way in the CLI's
  process. Addresses and secrets are read together, and a sign-in secret saved for other
  addresses is refused before any call.
- **The kit's signed-in web calls** (point 4, A8, A11, B2): the kit's helper sends
  `Authorization: <scheme> <token>` only to the side's base address, over `https`, refuses a
  redirect to another origin, and turns a 401 into a new typed outcome, `token-rejected`.
- **A rejected token** (point 4, A6, A7, B4, B6, C4, C5): the worker marks that token stale,
  refreshes, and reruns the task once at once through the engine's normal retry path, counting
  against neither the task's tries nor the delivery's; an event fetch hands its events back
  untried. A second rejection after a refresh fails the task and pauses the side for 5 minutes.
- **A failed sign-in** (point 5, B1, B9): the row records when and why; the side's tasks fail at
  once with "sign-in failed: <reason>. Fix the connection's secrets"; the connection's page shows
  a **Sign-in** line per side. Changing a side's sign-in settings or secrets clears its token;
  changing its token address or base address also clears its sign-in secrets, which the
  operator enters again. One refresh token can't be saved on two sides.
- **The self-check** (A14): signs each side in through the same token service, skips a side
  that isn't set before any call, and warns when both sides use the same client id.

Not in this change: the redirect ("Connect" button) flow; sign-in kinds other than the two
grants; a fresh token sent to a host partway through a task; systems whose tokens last 5 minutes
or less (refused, B9); the email alert on a failed sign-in (#127).

How we will know it is broken: each token call logs one line on `fcon.connections` with the
tenant, connection, side, outcome and the OAuth error code, never a token, a secret or the
system's body; a new token and each failure are audited with the secrets masked. A failed
sign-in shows on the connection's page and fails the side's tasks with what to fix. No new
metric or alert (the email alert is #127). `docs/runbook.md` gets entries for a failed sign-in,
a refused refresh token, a sign-in secret saved for another address, and how to get a Zakya
refresh token (A15).

## Capabilities

### New Capabilities

- `oauth2-sign-in`: a connector package declares that its connection signs in with OAuth2; the
  hub gets, refreshes and shares one token per side, keeps the sign-in secrets from package
  code, retries a rejected token once, and stops the side's work when the sign-in fails, showing
  why on the connection's page.

### Modified Capabilities

- `connections`: the work through an OAuth2 side gets the current access token in place of the
  sign-in's secrets; the self-check warns when both sides use the same client id.

## Impact

- Code: `fcon_sdk.kit` (the `OAuth2` declaration, its check, the signed-in web helper, the
  `token-rejected` error); `fcon_sdk.boundary` (the new outcome on the wire, worker-only
  settings left out of a host's settings, `access_token` reserved); `fcon_server.connections`
  (the OAuth2 client, the token table's store, clearing on edits, the one-snapshot read, the
  connection page's Sign-in line, the self-check); `fcon_server.catalog` (checking the
  declaration, refusing conflicting ones); `fcon_server.worker` and `fcon_server.hosting`
  (signing in before a host starts, the rejected-token rerun for reads, deliveries and event
  seals); `fcon_server.delivery` and `fcon_server.engine` (attempts recorded, chargeable tries
  counted apart); `fcon_cli` (local runs and deliveries sign in).
- Data: a migration that only adds: the table `fcon.connection_token`; on
  `fcon.connection_secret`, the addresses a sign-in secret was saved under; on the task, the
  one free rerun used; on a delivery attempt, whether it is chargeable.
- Tests: inner tests with a stub token address; acceptance scenarios against the simulator's
  ERP (client credentials) and POS (refresh token), through a test connector package.
- Docs: `docs/runbook.md`, `docs/architecture.md` (the worker calls token addresses),
  `docs/requirements.md` § 7 (R13.12, R13.20's note), ADR 0044; the new SDK surface noted on
  #25.
- Size: one PR, likely over the usual 600 lines.
- Undoing it: the migration only adds; a package that declares no `sign_in` runs as before, and
  the previous version runs against the new tables.
