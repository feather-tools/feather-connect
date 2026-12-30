# 0064. Commands that change the product's data go through the server

- Status: accepted (the owner, 30-Dec-2026)
- Date: 2026-12-30
- Decision-makers: the project owner
- Decided in: issue #209 (the comments of 29 and 30-Dec-2026; `openspec/changes/server-only-data-changes`)

## Context and Problem Statement

Some `fcon` commands open the product's database and write to it themselves, as `system:<name>`:
`fcon data deliver` sent a route's deliveries in its own process, and `fcon data retry`, `skip`,
`replay` and others moved the ledger. Each such command is a second way to do what the server and
the workers already do. The command-line sender kept missing the worker's checks (#207's reviews),
the audit log could not say who acted, and the commands need the database's address, which
developers don't get (the owner, 25-Dec-2026).

The owner, 30-Dec-2026: "I don't want any local calls without the server ... it's always better to
use our product server wherever possible. So it will be like test app production environment. So
we don't have to build it in two ways."

## Considered Options

- **Through the server.** A command that changes data calls the server's API with a token; the
  server checks the rights, the row version and the reason, and audits under the token's user.
- **Keep the local commands** beside the server's, sharing the service functions.

## Decision Outcome

Chosen option: "through the server". One way to change data, the one the dashboard and the API use,
in every environment: a developer's, a test one and production.

The exceptions run where no server can answer yet, or none can help:

- `fcon server` and `fcon worker`, the product's own processes;
- the upgrade step, `fcon db upgrade`, which runs before the server starts;
- making the first administrator and getting an administrator back in (`fcon users add`,
  `fcon users reset-password`), when nobody can sign in;
- sealing secrets again under a new key (`fcon secrets reseal`), which needs both keys, held only on
  the server's machine.

A developer's `fcon new`, `check`, `test` and `build` read only the project's files.

A test of fcon-cli lists the command modules allowed to open the store, each as an exception or as
still to move; a new command that opens it fails the test until someone adds it on purpose.

### Still to move

Found while making this decision; each changes data in the database directly today. Moving them is
work for later changes, as the owner orders it:

- `fcon users disable|enable|set-role|set-grants` (the Users page does these through the server).
- `fcon tokens add|revoke` (the Tokens page).
- `fcon catalog record` (a version published and installed goes through the server).
- `fcon settings set|clear` (a route's or dataset's settings on its page).
- `fcon connections set|clear|secret|clear-secret` (a connection's page).
- `fcon readiness close`.
- `fcon registry indexes add|remove` and `fcon registry limits`.
- `fcon data read` and `fcon data push`, which put data into a dataset.

### Consequences

- Good: one sender and one set of moves; every change audited under who made it; developers need a
  token, not the database's address.
- Bad: a developer runs a worker to see their project deliver, and a server to act on deliveries.
- The read-only `fcon data` commands (`deliveries`, `follow`, `set-aside`, `waiting`, `versions`,
  `record`) still read the database; they change nothing, so the rule doesn't name them.
