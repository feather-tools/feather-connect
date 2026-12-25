## Why

Feather Connect keeps the secrets it is given (a connection's API keys, OAuth2 tokens, a package
index's password) encrypted in the database, under a key kept outside it. That key has to be
changed the first time it leaks, or a person who knew it leaves. Today the old key can be given
beside the new one, but it can never be taken away until somebody types every secret again, so in
practice a leaked key stays in force. This change (issue 129, R10.14, milestone M1) adds the
missing step: one command moves everything to the new key and says when the old one can go.

## What Changes

- **`fcon secrets reseal`**, run by an administrator where the server runs: opens everything
  sealed under the previous key and seals it again under the current one, one stored row at a
  time, each in a short transaction, while the server and the workers run (design decisions 1 to 3).
- **Everything the key seals**, not only connection secrets: connection secrets (webhook secrets
  among them), a side's OAuth2 access token and the refresh token its system gave, and package
  indexes' passwords; and the keyed hash that finds a refresh token used twice (decision 4).
- **What it says**: how many secrets it sealed again; each one neither key opens, by its place,
  with what to do; and whether the previous key can be removed now.
- **Audited once per run**, with the counts, who ran it and the reason given; never a secret or a key.
- ADR 0051: resealing is written without an audit record per row and leaves each row's version and
  who changed it as they were.
- A runbook entry for changing the key, and the deployment guide's paragraph about it.

## Capabilities

### New Capabilities

- `secrets-key`: changing the key that stored secrets are encrypted with: every secret moves to
  the new key while the server runs, and the administrator is told when the old one can be removed.

### Modified Capabilities

None. What a connection shows, and what work gets, stays as `connections` says.

## How we will know it is broken

- **The command itself**: exit code 1 while the previous key can't be removed or a secret needs a
  person, each named with what to do; 0 when there is nothing left to do.
- **Logs**: the workers' existing warning for a secret that does not open names its connection
  and secret. The command writes no log of its own: its output and the audit record say it all.
- **Measures and alerts:** none; the change runs only when an administrator runs it. The runbook
  gets the entry "Changing the key secrets are encrypted with".

## Impact

- Code: `fcon_server.resealing` (new), `fcon_server.connections` (the key's hash, the tokens'
  places, keeping a new refresh token across a reseal), `fcon_server.registry` (a password's
  place), `fcon_server.store` (one more statement across tenants, one way to audit a run),
  `fcon_server.users` (one right, the audit log's name for it), `fcon_cli` (`fcon secrets`).
- Database: no migration.
- Docs: `adr/0051`, `docs/runbook.md`, `docs/deploy.md`, `docs/server-commands.md`,
  `docs/architecture.md`, `docs/requirements.md` § 7.
- Not in this change: making or storing a key; `FCON_SECRET_KEY`, which seals nothing stored; a
  page for it on the dashboard.
