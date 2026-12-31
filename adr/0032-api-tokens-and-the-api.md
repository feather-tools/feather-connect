# 0032. Server commands reach the server through a JSON API with tokens an administrator makes

- Status: accepted; amended by [0050](0050-administration-on-the-dashboard.md) (administration on the dashboard too) and [0065](0065-a-flow-runs-only-through-a-hub.md) (a token from the environment or `.env`)
- Date: 2026-12-05
- Decision-makers: the project owner (accepted 5-Dec-2026)
- Decided in: issue #57 (build 7 of issue #49, point 7 and round 1's server commands)

## Context and Problem Statement

Issue 49 agreed that server commands (`status`, `runs`, `retry`, `query`, and later `publish`,
`install`, `switch`, `promote`) go "through the API with a token", over the same service layer
as the dashboard, and that a token carries its environment, role and personal-data grant. The
server had pages and sessions only: no API and no token.

## Considered Options

- A JSON API under `/api/v1/`, every route behind one token check on its router; tokens are
  rows of their own, made by an administrator on the server's machine, stored as SHA-256.
- The dashboard's session cookie, got by signing in from the terminal.
- Tokens that belong to a user, acting with the lower of their own role and the user's.
- Tokens apart from users, revoked by hand.

## Decision Outcome

Chosen option: "a JSON API with tokens of their own, each belonging to a user", because CLI, CI
and AI agents have no browser, one check on the router closes every route by default, and a 256-bit random token
needs no slow hash. A token has a name, a role (viewer, operator or developer: administration
stays on the server's machine), the personal-data grant or not, and an expiry (90 days by
default, at most 365); it is shown once. Each token belongs to a user (owner, 5-Dec-2026; R10.13): at each request it acts
with the lower of its own role and its user's, needs the user's personal-data grant too, and is
refused while the user is disabled. CI and agents get users of their own. Its actor is `token:<id>`, its rights go through the
one rights check (ADR 0016), and refusals are audited. Addresses and tokens on the command line
come only from the developer's environment or `fcon.local.toml`, over https except to the same
machine, with no redirect followed.

### Consequences

- Good, because the packaging commands (issues 65–69) add routes and commands on the same
  check, rights and error form.
- Good, because the services stay apart from the routes, so a page can call the same one.
- Bad, because a token is a long-lived secret on someone's machine or in CI; expiry and revoke
  limit the harm.
- Good, because demoting or disabling a person takes effect on their tokens at once.
- Bad, because CI and every agent need a user of their own.
- Rejected: session cookies (a sign-in flow in a terminal, forged requests to defend against);
  tokens apart from users (a demoted or disabled person's tokens would keep acting until revoked
  by hand).
