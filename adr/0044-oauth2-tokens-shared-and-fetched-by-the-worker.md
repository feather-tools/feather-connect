# 0044. OAuth2 tokens are fetched by the worker and shared in one table per side

- Status: accepted (the owner, 21-Dec-2026)
- Date: 2026-12-20
- Decision-makers: the project owner
- Decided in: issue #88 (`openspec/changes/oauth2-tokens`)

## Context and Problem Statement

Zakya (#123) and SAP S4 CPI (#124) sign in with OAuth2: a client secret, or a refresh token an
operator got once, is traded for an access token that lasts about an hour. Many workers and
package hosts run tasks for one connection at once. If each asked for its own token, the other
system would be asked for many tokens an hour (Zoho refuses a refresh token after 10 in 10
minutes), and every host would hold the long-lived secrets that can mint new tokens. R13.12 asks
for tokens shared across workers and hosts, stored encrypted per tenant.

## Considered Options

- The worker signs in and keeps one token per tenant, connection and side in a table of the
  product's database, sealed under ADR 0036, refreshed by one worker at a time under a fenced
  lease; hosts get only the access token.
- Each package host signs in itself, with the secrets handed to it, and keeps its token for the
  life of the host.
- The worker signs in, keeping tokens in its own memory, shared by the hosts it runs but not with
  other workers.
- An outside token broker or secret manager that issues tokens to workers.

## Decision Outcome

Chosen option: "the worker signs in and keeps one token per side in a table". It is the only
option that holds R13.12 across workers without a new service: the database is already the one
place workers agree, its clock already orders leases (convention 12), and secrets are already
sealed there (ADR 0036). Keeping the sign-in in the worker keeps the client secret and refresh
token out of package code, as ADR 0043 keeps webhook secrets out of it.

### Consequences

- Good, because the other system sees one sign-in per side however many workers run, and a
  refresh token it replaces is kept for everyone.
- Good, because package code never holds a secret that can mint tokens; a leaked access token
  lasts at most its hour.
- Bad, because the worker now calls outside systems' token addresses itself, so it needs their
  network access, and the product's database holds live access tokens (sealed).
- Bad, because a new table, a lease and a budget per side are more moving parts than a host
  signing itself in.

## More Information

The host signing in was rejected: every host would hold the refresh token and ask for its own
token, breaking the limit and the secret boundary. Tokens in a worker's memory were rejected:
with two workers, the system is still asked twice, and a rotated refresh token known to one worker
would be lost to the other. An outside broker was rejected for M1: a new service to run and
secure, for one table's worth of state. The details (the lease, the generation, the budget, what
a rejected token does) are in the change's `design.md` and issue #88's agreed design.
