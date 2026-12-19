## Why

A connector today is a `Source` or `Destination` class with settings, and a flow has to know its
insides to use it. So a connector can't ship ready to use, a flow can't change one part of it, a
customer can't add to it without copying it, and a connection's one set of credentials is used for
reads and writes alike. The connectors of the first flows (Postgres #121, Zakya #123, SAP S4 CPI
#124) and the SAP product feed template (#125) all need one way to be built, installed, used and
checked. This change (issue 118) is that way: the connector kit's packages (R13.1, R13.6, R13.13
to R13.17, R13.20).

What people get. A developer uses a connector package's stream or operation by its name, sets
only what the package lets a flow set, and can add a stream or operation of their own, or build
on one, without touching the package. Someone else's connector installs and works like a built-in
one. An operator sets a connection's read side and write side apart, so reads never hold write
credentials, and a missing side stops a call before it reaches the other system. Testing a
connection runs the package's self-check: each side signs in, each stream reads a little, and an
operation tries a write that changes nothing where it can. Developers and operators list the
connector packages the deployed flows use, with what each can do, from the command line and on a
Connectors page.

## What Changes

- **Connector packages.** A connector package is a Python distribution, named
  `fcon-connector-<system>` when built in, in `packages/connectors/` (#118 point 11). It declares
  in code its connection's settings, its capabilities (read modes, how it is safe to repeat, how
  it deletes, its call limits), a catalog of named **streams** (reads) and **operations**
  (writes), each with its key, fields, change detection, default settings and the settings a
  flow may override, and a self-check. It registers through the `fcon.connectors` entry point,
  so a package someone else wrote is found the same way (R13.6).
- **Using one in a flow.** `package.stream("invoices", connection="pos", lookback="10m")` and
  `package.operation("prices", connection="pos", pricebook="Retail")` give today's `Source` and
  `Destination`. A dataset takes the stream's key and change detection unless it gives its own,
  so `Dataset` and `Route` keep their meaning. Any other keyword is refused when the code loads,
  naming the ones allowed.
- **Extending one** without changing the package: a flow can add a stream or operation of its
  own on the package's connection, or subclass one and use it by the same name.
- **Versions.** The flow package's lock file pins each connector package (R13.16); the catalog
  records which package and version each dataset and route uses, read from what is installed.
- **Read and write sides.** Every connection made by a package has a read side and a write
  side, each with its own settings and secrets, named the same in every connector (R13.20). A
  stream's work gets only the read side's values, an operation's only the write side's. A side
  with no values stops the call before anything is called: "read not configured" or "write not
  configured". The Connections pages and `fcon connections` show and set each side.
- **The self-check.** Testing a connection (`fcon connections test`, and the Test button on its
  page) runs its package's self-check: each set side signs in, each stream reads one small
  block, and each operation tries a write that changes nothing where the package can. It reports
  a line per side, stream and operation, and warns when both sides use the same credentials.
  `fcon connectors check <connection>` runs the same test (R13.1).
- **The listing.** `fcon connectors list` and a new **Connectors** page list the connector
  packages that the recorded flow packages use: name, version, streams, operations and
  capabilities, and which flows use them (R13.1). The page takes the UI route: mockups agreed in
  the issue first, then an independent verifier.

Not in this change: a real connector (Postgres #121 is the first); the conformance check and
support levels (R13.5, #28); the shared web client, budgets and OAuth (R13.10, #46, #88);
installing packages into a package host (#64); templates (#125). The in-memory test connectors
stay as they are.

How we will know it is broken: one `fcon.connectors` log line per self-check (tenant,
connection, outcome per line, never a value) and per refused binding at load; a "not
configured" failure is a task's failure with that reason. No new metric or alert;
`docs/runbook.md` gets an entry for "read not configured" and "write not configured", and for a
self-check warning that both sides share credentials.

## Capabilities

### New Capabilities

- `connector-packages`: a developer uses a connector package's streams and operations by name,
  sets what it allows, extends it, and lists the packages in use with what they can do.

### Modified Capabilities

- `connections`: a connection made by a package has a read side and a write side, each set and
  used apart; testing a connection runs its package's self-check.

## Impact

- Code: `fcon_sdk` (the kit: package, stream, operation, capabilities, sides, self-check; the
  catalog writes the package, version, stream or operation and side; the host's test task runs
  the self-check); `fcon_server.connections` (fields per side, a task gets only its side, the
  self-check's lines kept with the test); `fcon_server.catalog` (connector packages recorded per
  package version, listed); a Connectors page; `fcon-cli` (`fcon connectors list | check`).
- Data: one migration that only adds: the connector packages a package version uses, and the
  self-check's lines on a connection's test.
- Workspace: `packages/connectors/*` and `packages/templates/*` become uv workspace members; a
  small example package under the tests drives the scenarios (convention 9: generic names).
- Docs: `docs/architecture.md` (the six layers), `docs/runbook.md`, `docs/requirements.md` § 7
  (R13.1, R13.6, R13.13 to R13.17, R13.20), README's flow example. ADR 0041.
- Size: one PR, over the usual 600 lines (owner, 18-Dec-2026, #118 point 12).
- Undoing it: the migration only adds; code that uses no package records exactly as before; a
  connection used by no package keeps one set of values, as today.
