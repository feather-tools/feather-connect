## Context

Issue #129 is the agreed scope; ADR 0036 already opens with a previous key, and ADR 0044 adds the
OAuth2 tokens. What is sealed under `FCON_ENCRYPTION_KEY` today, found by every `*key_id` column
of the schema:

| Where | What | Place sealed in |
|---|---|---|
| `connection_secret.sealed` | a connection's secret, a webhook's and a sign-in's included | tenant, connection, secret |
| `connection_token.access_sealed` | a side's access token | tenant, connection, `<side>.#access` |
| `connection_token.refresh_sealed` | the refresh token the system gave | tenant, connection, `<side>.#refresh` |
| `connection_token.refresh_hash` | not sealed: a keyed hash that finds one refresh token on two sides | - |
| `package_index.password` | a package index's password | tenant, `package index <url>`, `password` |

```mermaid
flowchart LR
  admin["Administrator<br/>fcon secrets reseal"] --> cmd["fcon_cli.secrets"]
  cmd --> svc["fcon_server.resealing"]
  svc -- "1. which rows are not under the current key,<br/>across tenants" --> pg[("Postgres")]
  svc -- "2. each row: lock, open, seal, write;<br/>its own transaction" --> pg
  svc -- "3. which rows are left;<br/>one audit record a tenant" --> pg
  live["Server and workers<br/>new key + previous key"] -- "read and write meanwhile" --> pg
```

## Goals / Non-Goals

Goals: one command that moves everything, safe beside a running server, to stop and to run again;
a verdict on the previous key; one audit record a run; the runbook.

Non-goals: making keys; more than one previous key; checking values already under the current key.

## Decisions

### 1. A command on the server's machine: `fcon secrets reseal`

Run like `fcon registry` and `fcon users`: an administrator, on the server's machine, with the
server's own settings (`docker compose exec server fcon secrets reseal`), so the two keys are the
ones the server runs with and never travel. `--by` names the administrator who runs it: the
run is that user's (`user:<id>`), checked with their own role, and its audit reason is the command's
name, then `--reason` if given (the owner, 25-Dec-2026). The name is not proved: whoever has the
server's shell already has its database and its keys.

Rejected: `system:fcon-secrets` as the actor (says what ran, not who, for the one command that
touches every secret); asking for the user's password (guards nothing from someone with the
database). Also rejected: through the API with a token, as `fcon budgets` (a long request, and a new remote way
to touch every secret, for something done once a year by the person who changes the server's
settings anyway); part of `fcon connections` (it covers package indexes too); by the server at
start (nobody asked for it, and several servers start at once).

### 2. One row, one short transaction, under the row's lock

The rows not under the current key are listed first, across tenants (keys belong to the install,
not to a tenant), by table and id only. Then each is handled alone: lock it (`FOR UPDATE`), leave
it if it is gone or already under the current key, open, seal, write. An operator or a worker who
replaces the value meanwhile either finished first, and the row is seen as theirs, or waits a few
milliseconds and overwrites ours; an older value can never land on a newer one (convention 20).
Stopping anywhere leaves every row whole under one key or the other, and the next run lists only
the rest. There are as many rows as connections have secrets: tens to hundreds.

Rejected: batches of many rows per transaction (two rows locked at once can deadlock with an
address change, which removes two secrets, and the operator could be the one refused); updating
only where the bytes read are unchanged, without a lock (as safe, but needs a second look at each
row that moved on); one transaction for everything (holds every secret's lock till the end).

### 3. A moved row keeps its version, and who changed it and when

Its value is the same, so `row_version`, `updated_at` and `updated_by` stay. The connection's page
promises who set a secret and when; an operator's form stays valid; and a side's access token is
bound to its secrets' versions (`SideValues.fingerprint`), so a new version would make every
OAuth2 side sign in again at once, against systems that limit sign-ins. The rows are written with
plain SQL and no record each; the run writes one audit record in the caller's tenant and
one in each other tenant it moved rows of, an `update` of `fcon.encryption_key` (a name in the log,
not a table) with the counts. It is written when the run ends, stopped or failed too. ADR 0051.

Rejected: `tx.update` for each row (an audit record per secret, and all of the above lost).

### 4. The refresh token's hash moves with its token

The hash is made under the current key, so after a key change a refresh token pasted on two sides
is no longer noticed. For a hash under the previous key, the run finds the value it was made from,
the refresh token the system gave or one of the side's secrets, by hashing each under the previous
key, and hashes that under the current one. When another side took the same token meanwhile, none
is kept, as when a dropped token's hash can't go back. A worker whose sign-in began before the
move and lost its lease compares the hash to decide whether to keep a new refresh token; it now
also accepts the hash of the token it signed in with under the current key, so none is lost.

Rejected: leaving the hash (a silent gap in C3 of issue 88); asking the catalog which secret is
the refresh token (more reading, and wrong for a connection the code no longer names).

### 5. The verdict comes from the database, after the run

The rows are listed again. One that this run could not open is named with what to do. Any other
was sealed while the run went on by a process that still has the old key as its own: the previous
key stays, and the command says to restart what still runs with it and run again. With none, the
previous key can be removed. Exit code 0 when nothing is left to do, 1 otherwise. An access token
that does not open needs nobody (a worker gets a new one), so it is named but changes nothing.

Rejected: trying again until none is left (with a server on the old key it would never end,
convention 19).

## Threats (security-baseline)

- A signed-in user or a token's holder moves or probes secrets: there is no route; the service
  checks the administrator's right all the same (test: an operator is refused).
- Someone with the server's shell names another administrator: not stopped, since they could write
  the database directly; the documentation says the name is taken as given.
- A secret or a key shows in the output, the log, an error or the audit: only places and counts
  are ever written (test: every one is searched for the values and both keys).
- A sealed value copied to another row is made valid by being sealed again there: it is opened at
  its row's place first, and refused (test: a moved value is named, not sealed).
- One tenant's run reads another's secrets: each row is opened and written in its own tenant's
  context, and its audit record holds that tenant's counts only (test: two tenants).
- The command runs with other keys than the server's: it would seal under a key the server hasn't.
  The runbook runs it inside the server's container.

## Risks / Trade-offs

- A run killed outright (not Ctrl+C) leaves moved rows with no audit record; the next run's record
  counts only its own.
- The command can't see a server still running with only the old key until it seals something; the
  runbook restarts all of them first, and runs the command a second time before removing the key.

## Migration Plan

No migration. Undoing it: give the old key as `FCON_ENCRYPTION_KEY`, the new one as the previous,
and run the command again.

## Open Questions

None for the build. The owner accepted ADR 0051 on 25-Dec-2026.
