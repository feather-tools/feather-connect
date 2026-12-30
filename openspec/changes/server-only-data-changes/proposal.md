## Why

Two senders deliver today: workers, and `fcon data deliver`, a developer's tool that sends a
route's deliveries in its own process. The command-line sender kept missing the worker's checks in
#207's reviews, needs the product's database address, and its writes say only `system:fcon-data`.
`fcon data replay`, `reverse`, `dismiss` and `xref --set` change the ledger the same way, straight in
the database. The owner decided on 29- and 30-Dec-2026 (issue 209, candidate 2 and the comments of
30-Dec): only workers deliver, and every command that changes the product's data goes through the
server with a token, "so we don't have to build it in two ways", as a test, an app and a production
environment all work.

What people get: one way to send, the worker's, whose checks the dashboard shows; every change to
the ledger audited under the person or token who made it, with the reason.

## What Changes

- **BREAKING** `fcon data deliver` is removed. Workers deliver; a developer runs a worker on their
  project, as the acceptance suite now does.
- **BREAKING** `fcon data replay`, `reverse`, `dismiss` and `xref` are removed. Replay, reverse and a
  record's id at the destination (shown and corrected) join `fcon deliveries` and the API, at the
  version read, audited, with a reason; dismiss is already there (#269).
- A worker setting, `FCON_WORKER_RETRY_WAIT`, sets the first wait before a passing error is tried
  again (default a minute). The acceptance suite sets 5 seconds.
- A new project convention (22): a command that changes the product's data calls the server with a
  token; the commands that must stay local are named as the only exceptions.
- The acceptance scenarios that delivered with `fcon data deliver` deliver with a worker. The
  killed-part-way scenarios kill a worker instead; the one a crash-recovery scenario already covers
  is dropped.

Not in this change: `fcon run` and `fcon.local.toml` (#271); the read-only `fcon data` commands;
the other local commands that change data, listed for the owner in the PR.

How we will know it is broken: nothing new to log or alert on. Every move keeps its audit record;
a worker logs each delivery as before.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: a delivery a killed worker left part-way goes on without sending anything twice.
- `server-commands`: an operator also replays and reverses a delivery and corrects a record's id at
  the destination, with a token.
