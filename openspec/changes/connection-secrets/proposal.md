## Why

No store's point-of-sale credentials can reach a worker today: a connector's settings and secrets
have values only in a developer's `fcon.local.toml`, and a worker hands a package host none
("area 2" in `fcon_server.worker.reads`). So the trial can't call a real system. This change
(issue 105, the server and command-line half of #87's connections design) lets an operator set a
connection's settings and secrets on the server, from the command line, through a service the
pages of #87 will call later (R8.6).

What people get: an operator lists the connections the deployed code names and sees each
setting's value in force and where it comes from, the code or an operator (who, when) (R1.9, the
owner's rule of 13-Dec-2026); overrides a setting and clears it back to the code's; sets or
replaces a secret, which is never shown again, only "Set" or "Not set" with who and when (R8.5,
R10.3); tests a connection and sees OK or why not; and every change needs a reason, is audited
without a secret's value, and applies only at the version it read (R8.5, R9.2, convention 13). At
run time a worker hands a connection's settings and secrets only to the package host of the task
that uses that connection, and its logs mask them (R2.17, R10.3).

## What Changes

- **A connector names its connection.** A source or destination gets a `connection` name (for
  example `erp-prices`), written to the catalog; it is how the server knows which settings and
  secrets go to which task. A connector can also say how to test its connection (`test`). Code
  that names no connection is recorded exactly as before.
- **Connections on the server.** The connections are the names the catalog's entries in code use;
  each one's settings are its connectors' settings. An operator's value of a setting overrides the
  code's default and can be cleared back. A secret is set or replaced, never read back: it is
  stored encrypted with a key kept outside the database (`FCON_ENCRYPTION_KEY`, ADR 0036).
- **Every change** needs a non-blank reason (in every environment, not only a protected one: the
  owner's design point 4), is audited with the old and new value (a secret as "changed"), and
  takes an optional version read earlier: a change made meanwhile refuses it as changed by
  someone else. Every refusal is audited too.
- **Test a connection** with `fcon connections test <name> --package <folder>`: the package's
  code, checked against the catalog, runs the connector's test in a package host with the stored
  values; the result (OK, or the reason, masked) is kept with its time and shown.
- **Commands:** `fcon connections list | show | set | clear | set-secret | test`. `set-secret`
  reads the value from the terminal without echo, or from standard input, never from the command
  line, where it would stay in the shell's history.
- **At run time** a read or deliver task's host gets the operator's values of its connector's
  connection as the environment layer, and only the secrets its connector's settings name; the
  worker needs `FCON_ENCRYPTION_KEY` to open them.

Not in this change: the pages, Approvals → Holds and the action buttons (#87, on #86's shell); a
test started from a page (#87 decides how a page reaches a worker); removing a secret (the agreed
design has only Set and Replace); re-sealing secrets under a new key (R10.14, M1.1); the same
commands through the API with a token (R8.6 stays partial). Per store (#105 point 8): #94 gives
each store row a connection name; the server already answers per connection name, so whichever
of #94 and this change merges second points a store's slice at its row's connection.

How we will know it is broken: one log line under `fcon.connections` per change, refusal and test
(tenant, connection, setting or secret name, who, outcome; never a value of a secret) and one
`fcon.worker` warning when a task's secrets can't be opened (no key, or another key). No new
metric or alert: a failed test or a task failing with "the secret … has no value" is what an
operator sees; `docs/runbook.md` gets an entry for both.

## Capabilities

### New Capabilities

- `connections`: an operator sees and sets a connection's settings and secrets on the server,
  tests it, and a task gets them at run time.

### Modified Capabilities

None.

## Impact

- Code: `fcon_sdk` (a connector's `connection` and `test`; the catalog writes the connection; the
  host's `test` task); new `fcon_server.connections` (the connections the code names, the values,
  sealing, the service); `fcon_server.users.rights` (see, change and test connections, operator
  and above); `fcon_server.hosting.session` (a test task); `fcon_server.worker` (values handed to
  read and deliver tasks); `fcon-cli` (`fcon connections`, `FCON_ENCRYPTION_KEY` for commands and
  workers).
- Data: one migration that only adds three tables (a connection's settings, its secrets, its
  tests).
- Dependency: `cryptography` (AES-GCM), ADR 0036.
- Deployment: `FCON_ENCRYPTION_KEY` for the server and the worker in `deploy/compose.yaml`,
  `deploy/.env.example`, `docs/deploy.md`; `scripts/worktree_env.py` writes one.
- Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7 (R1.9, R8.5, R8.6,
  R10.3).
- Undoing it: the migration only adds; the previous version ignores the new tables and runs tasks
  without values, as today.
