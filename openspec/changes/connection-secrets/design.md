## Context

The agreed design is #87's connections comment (owner, 7-Dec-2026, points 1 to 6 and checklist
items 2 to 9), the owner's rule of 13-Dec-2026 (code default, operator override, clear, the value
in force shown with its source) and #105's scope. Already built: a connector's `Settings` with
typed fields and `Secret` names, resolved from three layers in the package host (#50, #53); the
host started with nothing of the server's and every line masked of the secrets it was handed
(#53); read and deliver requests with empty `settings` and `secrets` waiting for this change
(#82, #36); the store's audit with secret columns hidden (#12); operator settings of flows,
datasets and routes (#34), whose pattern this change follows.

```mermaid
flowchart LR
    op["operator<br/>fcon connections ..."] --> svc["fcon_server.connections<br/>(service: rights, reason, version, audit)"]
    page["#87's pages (later)"] -.-> svc
    svc --> cat[("catalog: connections<br/>the code names")]
    svc --> vals[("connection_setting<br/>connection_secret (sealed)<br/>connection_test")]
    key["FCON_ENCRYPTION_KEY<br/>(outside the database)"] --> svc
    svc -- "test: values" --> host1["package host<br/>(connector.test)"]
    worker["fcon worker"] --> vals
    key --> worker
    worker -- "read / deliver task:<br/>its connection's values only" --> host2["package host"]
```

## Goals / Non-Goals

**Goals:** an operator sees, sets, clears and tests a connection's values on the server from the
command line, through one service a page can call; secrets are write-only and encrypted at rest;
every change has a reason, is audited and is refused when made on a stale read; a task's host
gets its connection's values and nothing else.

**Non-Goals:** the pages and a test from a page (#87); removing a secret; re-sealing under a new
key (R10.14); the API with tokens; per-store connection names (#94 joins up, Decision 1).

## Decisions

### 1. A connector names its connection; the catalog keeps the name

A source or destination has `connection: str | None` (class attribute, or set by its
`__init__`), a name of lowercase letters, digits and `-`, as a package's name. `catalog_definitions`
writes `"connection": <name>` in the connector's item **only when it has one**, so the
definitions, and so the checksum, of code that names none are unchanged and workers keep hosting
recorded versions. A bad name is a `FlowCodeError` when the definitions are written.

The connections are the names the catalog's entries **in the code** use, at each entry's latest
recorded version: a dataset's `source.connection` and a route's `destination.connection`. The
server answers per connection name, so #94 only has to say which name a slice uses (its store
row's): `connection_of(definition)` is the one place that picks it.

- Rejected: a connection per dataset or route (the entry's name). Prices go to every store's
  system and one ERP serves two flows; a value would have to be set once per entry.
- Rejected: a separate declaration (`fc.Connection("erp-prices", Settings)`) in the flow module.
  One more thing to declare and keep in step with the connectors that use it.

### 2. A connection's settings are its connectors' settings; values are stored per connection

A connection's fields are the union of the `settings_schema` properties of every connector in
the code that names it, by property name; when two disagree, the first entry by name wins
(listed under "Deliberately not handled"). A plain field is set by its property name
(`base_address`); a secret by its secret's name (`x-fcon-secret`, `erp-api-key`), which is the
name the host resolves it by. An operator's value is text, checked with the SDK's own conversion
of an environment value (`fcon_sdk.settings`), so what the server takes the host takes too.

Value in force: the operator's, else the code's (`default` in the schema), else not set. A secret
is Set or Not set. One table per kind of value (Decision 8).

- Rejected: storing connection values in `fcon.operator_setting` (per catalog entry). Same
  reason as Decision 1, and its known-settings list is per kind, not per connector.

### 3. Secrets are sealed with Fernet under `FCON_ENCRYPTION_KEY` (ADR 0036)

`FCON_ENCRYPTION_KEY` is a Fernet key (32 random bytes in URL-safe base64), given to the server,
the worker and commands run on the server; a key that is not one is a settings problem that shows
how to make one. Each secret is sealed as one Fernet token of the tenant, the connection, the
secret's name and the value; opening checks the three names against the row, so a sealed value
copied to another row does not open. The row keeps the token and a key id (the first 16 hex digits
of an HMAC of a fixed label), so a value sealed under another key is told apart from a broken one.
An optional `FCON_ENCRYPTION_KEY_PREVIOUS` still opens what it sealed (`MultiFernet`), so the key
can be replaced the way `FCON_SECRET_KEY` is; a secret set again is sealed under the new key.
`cryptography` is the library (the Python Cryptographic Authority's, maintained, already in most
Python deployments). Owner, 14-Dec-2026: Fernet rather than AES-GCM.

Without the key, setting a secret is refused ("give the server FCON_ENCRYPTION_KEY"); seeing and
setting plain values still work.

- Rejected: deriving it from `FCON_SECRET_KEY`. The worker would hold the key that signs
  sessions (it holds none today), and rotating that key would make every stored secret unreadable.
- Rejected: Postgres `pgcrypto`. The key would travel into the database with each query, where
  statement logs can keep it.
- Rejected: secrets only in environment variables. An operator could not set or replace one from
  the server or a page.

### 4. Every change needs a reason, in every environment

The agreed design's point 4 and the owner's rule ("every change is audited with a reason"). A
blank reason is refused, and the refusal audited, also outside a protected environment, unlike
flow settings (#34), whose rule this change does not touch. A reason is at most 500 characters
(`LONGEST_REASON`).

### 5. A change can name the version it read

`show` prints each value's version (0 for one never set). `set`, `clear` and `set-secret` take an
optional `--version`: when given, the change applies only if the row is still at that version,
else "changed by someone else since it was read" (convention 13), audited as a refusal. Without
it the command reads and writes in one transaction, holding the row (`FOR UPDATE`). A first value
racing another first value meets the unique constraint and gets the same refusal. The pages
(#87) always send the version their form read.

- Rejected: `--version` required. A person at a terminal reads and writes in one command; the
  stale-read problem is a page's, and a script that cares can pass it.

### 6. A test runs the connector's `test` in a package host started by the command

`Source.test(ctx)` and `Destination.test(ctx)` are optional: they sign in with `ctx.settings`
and return, or raise with the reason. `fcon connections test <name> --package <folder>` checks
the folder's code is the recorded version (`check_code`, as a worker does), picks the package's
first entry in the code that uses the connection and whose connector has a test (datasets, then
routes, by name), starts a host and sends it a `test` frame with the connection's values; the
host answers `end` with `ok`, or `failed` and a reason, masked. The command stops a host that
gives no answer within 60 seconds ("no answer within 60 s"). Each test adds a row (time, who,
OK or the reason); the last one is shown. A failed test exits with 1.

- Rejected: a test task queued for a worker. It needs a new engine task kind and a way to wait
  for its end; the pages need that (#87), the command line doesn't.

### 7. A task's host gets its connector's connection values, and only those

`fcon_server.worker`'s read and deliver requests get, for the connector's connection:
`settings = {"environment": {field: text}}` with the operator's values of the fields that
connector's schema has (another connector's fields would be refused as unknown), and
`secrets = secrets_for_task(schema, opened)`, only the secrets its schema names. A connector with
no connection gets neither, as today. A secret that can't be opened (no key, another key) is left
out and the worker logs a warning naming the connection and secret; the host then ends the task
with the SDK's "the secret … has no value", which says what to do. Package code never sees the
database address or the key: the host's environment stays as #53 built it.

### 8. Three tables, only added

- `fcon.connection_setting` (rows change): `connection`, `setting`, `value` (text, null once
  cleared, never deleted, as `fcon.operator_setting`), unique `(tenant_id, connection, setting)`.
- `fcon.connection_secret` (rows change): `connection`, `secret`, `sealed` (bytea, a secret
  column the audit shows as "(secret changed)"), `key_id`, unique `(tenant_id, connection, secret)`.
- `fcon.connection_test` (rows only added): `connection`, `is_ok`, `reason` (null when OK),
  indexed `(tenant_id, connection, created_at)`.

A connection is a name, not a row: the code owns which ones exist, as for catalog entries no
longer in the code, values of a connection the code no longer names are kept and flagged in
`list` ("no longer in the code").

### 9. `set-secret` never takes the value on the command line

The value is read from the terminal without echo (`getpass`), or as the first line of standard
input when it is not a terminal (`printf %s "$KEY" | fcon connections set-secret …`). A value
shorter than 4 characters is refused: the masker leaves shorter values alone (`SHORTEST`), so it
would show in logs. The command prints only "set the secret … of …".

## Threats

- **A viewer, or a token holder with less right,** tries to see or change connections: the service
  checks `SEE_CONNECTIONS`, `CHANGE_CONNECTIONS`, `TEST_CONNECTIONS` (operator and above) first,
  in one place (`require`); tested per action.
- **Anyone with the command line's or a page's output** looks for a secret: no read path returns a
  secret's value; output, `show`, the audit (secret column hidden) and the change log lines carry
  only its name; tested by searching output, logs and every table for the value.
- **Someone with a database copy** (a backup) reads secrets: only sealed bytes are stored; the key
  is outside the database; tested by scanning every table for the value.
- **A sealed value moved to another connection or tenant** to make a task reveal it: the
  token holds tenant, connection and name, checked on opening; tested by opening a moved value.
- **Package code of one connection** asks for another's secrets: a host is handed only its task's
  connector's secrets (Decision 7); tested with two connections.
- **A connector's error or log** echoes a secret: the host and the supervisor mask every handed
  secret of 4 or more characters, and shorter secrets are refused (Decision 9); tested.
- **Two operators** overwrite each other: version check and row lock (Decision 5); tested.
- **A secret in shell history**: `set-secret` takes no value argument (Decision 9).

Checklist (`security-baseline` § 2): permissions, input (kinds, lengths, names), secrets and audit
apply and each has a test; output escaping, sessions, forms, headers, redirects and uploads don't
apply (no page); the new dependency has ADR 0036 and is audited in CI.

## Risks / Trade-offs

- Losing `FCON_ENCRYPTION_KEY` loses every stored secret: operators set them again. The runbook
  says to keep it with the database's backups, apart from them.
- More than 600 changed lines: the SDK, server, worker and command line parts are needed together
  for the trial; each is in its own module.

## Migration Plan

One migration that only adds three tables. Undo: the previous version ignores them and hands no
values, as today. Deploy: set `FCON_ENCRYPTION_KEY` for the server and the worker before the first
secret is set.
