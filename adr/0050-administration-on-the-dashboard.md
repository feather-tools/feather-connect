# 0050. An administrator looks after users, tokens and the registry on the dashboard too (amends ADR 0032)

- Status: proposed (for the owner to accept with the change)
- Date: 2026-12-24
- Decision-makers: the project owner
- Decided in: issue #176

## Context and Problem Statement

ADR 0032 has tokens made by an administrator "on the server's machine", and administration stay
there, so no token has the administrator's role. R7.7 and R7.8 ask for pages where an administrator
looks after users, tokens, package indexes and the audit log. Someone signed in as an administrator
can then do from a browser what needed a shell on the server.

## Considered Options

- Pages for an administrator signed in, over the services the commands call; a token still never
  has that role, and the first administrator is still made on the server's machine.
- Pages that only show, with every change on the server's machine.
- Pages, and an administrator's token for the API.

## Decision Outcome

Chosen option: "pages for an administrator signed in", because it is what the requirements ask, the
sign-in is already guarded (slowed guesses, sessions that run out, the form token, the Origin check),
and each change goes through the one rights check and the audit log. A token is shown once, in the
answer to the form that made it, and is kept only as its SHA-256; a password is typed, never shown.
The rest of ADR 0032 stands.

### Consequences

- Good, because administration needs no shell on the server.
- Bad, because an administrator's session taken over can now make users and tokens; the audit log
  shows it, and signing out ends every session.
- Rejected: pages that only show (R7.7); an administrator's token (a long-lived secret that could
  make others).
