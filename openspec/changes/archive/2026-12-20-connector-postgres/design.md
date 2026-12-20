## Context

The connector kit (#118, ADR 0041) declares a package as one `ConnectorPackage` object with named
`Stream`s and `Operation`s, each binding to today's `Source` or `Destination`. A stream's key and
change detection are fixed in its declaration, and the self-check reads each stream's first block
with its defaults. A destination's `deletes` is a class attribute. A Postgres package can't know a
customer's tables, so its streams and operations are *general*: the flow names the table, the key
and how change is found. This change builds issue 121's agreed design (owner, 20-Dec-2026),
points 1 to 10, in one PR. ADR 0042 holds the change table; this file holds the rest.

```mermaid
flowchart LR
    flow["flow package<br/>postgres.stream(&quot;table&quot;, table=, key=, cursor=)<br/>postgres.operation(&quot;upsert&quot;, table=, key=, deletes=)"] --> kit["fcon_sdk.kit<br/>general parts: key and change from options"]
    kit --> src["TableSource / QuerySource<br/>read side, read-only transaction"]
    kit --> dst["TableWriter / Appender<br/>write side, one transaction per block"]
    src -- "psycopg, TLS" --> shop[("operator's Postgres<br/>tables")]
    dst -- "psycopg, TLS" --> shop
    dst -- "same transaction" --> chg[("fcon_change<br/>(ADR 0042)")]
    check["self-check"] -- "sign in per side;<br/>probe row, rolled back" --> chg
```

## Goals / Non-Goals

**Goals:** the package (connection, two general streams, three operations, deletes per route,
the change table, find and reverse, the self-check), the kit's general parts, inner tests against
the Postgres 18 container, acceptance scenarios against a database in that container.

**Non-Goals:** change data capture (R3.15, M2); the self-check trying each table the recorded
flows use (its own issue); a private certificate authority for `verify-full`; installing into a
package host (#64); the conformance check (#28).

## Decisions

### 1. The kit's general parts: key and change come from the flow's options

`Stream` and `Operation` take `general=`, a function of the options a flow gave that returns the
part's key and, for a stream, its change detection, and `needs=`, the options it can't do
without. A general part may leave `key` and `change` out of its declaration. Binding one checks
`needs` (refused at load, "the stream table needs a key from the flow"), then calls `general` and
binds the part with that key and change, so the dataset takes them as it takes any stream's
(#118 decision 2) and the catalog shows them. The self-check reports a general stream as not
tried, "a flow names what it reads". Postgres's `table` stream needs `table` and `key`, and reads
`cursor`, `overlap` and `delete_cap` to give `Cursor(cursor, overlap)` or `Full(delete_cap)`.

Rejected: a helper that makes the flow's own stream per table (`postgres.table("orders", ...)`
over `own_stream`): every table would show in the catalog as the flow's own, not the package's,
and the listing would show no stream. Rejected: the flow giving the key and cursor twice, to the
stream for the source and to the `Dataset` for the hub: two places to get wrong.

### 2. `deletes` becomes an instance attribute, set from the flow's option

The engine reads `destination.deletes`; a Postgres operation sets it from its `deletes` option
(`apply`, `skip`, `soft`), with `soft_column` naming the column (`deleted_at` by default). Like
`settings` in #118, the attribute stops being a `ClassVar`; a class's own value still applies to
every instance that sets none. Rejected: one destination class per delete choice (three classes
per operation for one setting).

### 3. One transaction per block, a savepoint per row

A block is written on one connection in one transaction: the change table's rows and the table's
rows commit together or not at all (point 4). Each row is written inside a savepoint; a row
Postgres refuses for its data (a constraint, a type or value error) rolls back to its savepoint
and comes back `refused` with Postgres's message, so it is set aside and the rest of the block is
written, as the deliveries spec promises for every destination. A lost connection or a timeout
raises `Retry`; a missing change table or a refused right raises `Fail` with the table named.
Rejected: failing the whole block on one refused row, which breaks "a refused record is set aside
while the rest go on".

Postgres's message is passed on without its detail line, which can hold a row's values (`Key
(order_id)=(1002)`): only the primary message and the constraint's or column's name.

### 4. How each operation writes

- **upsert** (`repeat_safe = "update_by_key"`): reads the block's keys `FOR UPDATE` to keep the
  rows as they were, then `INSERT ... ON CONFLICT (key) DO UPDATE`. The key needs a unique index
  on the table; without one the block fails, saying so.
- **replace_slice**: refuses a block that isn't part of a complete version (the route must
  replace slices). With the delivery's first block it removes the slice's rows, the slice being
  the partition's values matched to columns of the same names and, for a slice with a time range,
  its time column between its start and end; each removed row goes to the change table. Then it
  writes as upsert. The empty slice's single empty block removes every row of the slice.
- **append** (`repeat_safe = "same_transaction"`): inserts a row per upsert, never updating;
  deletes are skipped. It writes the change table's row first with `ON CONFLICT DO NOTHING` and
  inserts the table row only where that row was new, so a block sent again appends nothing twice.

Every statement names tables and columns through psycopg's identifier quoting, never by
formatting text.

### 5. Reading: a named cursor in a read-only transaction

A read opens a read-only, repeatable-read transaction on the read side and a server-side cursor,
fetching `block_size` rows (500 unless the flow sets it) per block. A cursor stream reads `WHERE
cursor >= position - overlap ORDER BY cursor, key` and gives each block's last cursor value as
its position; the hub's fingerprints drop the rows read again. A full read orders by key. A query
stream wraps the flow's SQL as a subquery (`SELECT * FROM (...) AS q`), so the same filters and
order apply. Values Feather Connect keeps (text, numbers, `Decimal`, booleans, dates, times,
JSON) pass as they are; a UUID, and any other type, is read as its text. Rejected: `OFFSET`
paging, which skips or repeats rows as the table changes.

### 6. The connection: one psycopg connection per task, TLS by mode

The connection's `Settings`: `host`, `port` (5432), `database`, `user`, `password` (a `Secret`),
`tls_mode` (`disable`, `require`, `verify-full`; `verify-full` when unset) and `change_table`
(`public.fcon_change`). `verify-full` passes `sslrootcert` the file of the machine's trusted
authorities (`SSL_CERT_FILE`, else Python's OpenSSL's, else the system's bundle; none fails before
connecting), so the database's certificate is checked against them and the host's name:
`sslrootcert=system` would ask the OpenSSL bundled with psycopg's binary, which looks in a folder
no machine has. Every call's transaction runs in UTC (`set_config('TimeZone', 'UTC', true)` as its first statement, which a pooler passes, where a startup option may be refused). Each read or block
opens its own connection (10 s to connect, `application_name` `fcon`) and closes it. Rejected: a
pool kept by the package (hosts are short-lived; a pool outlives nothing). A database whose
certificate comes from a private authority uses `require` until a setting for its certificate is
added.

### 7. find and reverse read the change table

`find(change)` answers `applied` when the change table holds the change's idempotency key, else
None (it is asked only of a `search_first` destination, so it serves the review screens of
later issues). `reverse(block)` takes the block's changes' rows from the change table, and in one
transaction puts each row back as it was before (or removes it, when it was added) and marks the
change table's rows as reversed, so a reverse sent again does nothing twice. A block of a
delivery the change table no longer holds fails, "the record of changes no longer holds delivery
…", changing nothing. Each block's write removes up to two blocks older than 30 days, each whole
with its `written` row, so a reverse finds a block whole or not at all; a block another
transaction holds is skipped (`FOR UPDATE SKIP LOCKED`), and a reverse holds its own.

### 8. Tests

Inner tests run against the repo's Postgres 18 container, in a database of their own made from
`FCON_DATABASE_URL`'s server (`<database>_pg_connector`), marked `database`. The root
`pyproject.toml` adds the package's tests to `testpaths` and `fcon_connector_postgres` to
coverage, so its code is held to 100% like the product's. The acceptance scenarios make "the
shop's database" in the same container, with a read user and a write user, and install the
package into the scenario's flow package, as #118's scenarios install the till package.

## Threats (security-baseline)

- **SQL injection.** Tables and columns are quoted identifiers; values are parameters. A query
  stream's SQL is the flow's code, trusted like the rest of it (ADR 0041).
- **Credentials.** The password is a `Secret`, sealed per side; it never reaches a log, a reason
  or the catalog. Postgres's error detail, which can hold row values, is never passed on.
- **Reads changing data.** Reads run in a read-only transaction, whatever the read user may do;
  the README tells the operator to give the read side a user that may only read (R13.20).
- **Eavesdropping.** TLS with the certificate checked unless the operator turns it down.
- **Checklist:** input (quoted identifiers, parameters), secrets (sealed, masked), logs (no
  values), least privilege (one user per side), transport (TLS by default) — all hold.

## Risks / Trade-offs

- A reader can see a slice part replaced while a delivery runs (point 6, in the spec's Purpose).
- The change table doubles what a write stores for 30 days; the README gives its size per row.
- `sslrootcert=system` needs libpq 16 or later; psycopg's binary build ships one.

## Undoing it

Nothing in the product's database changes. Removing the package from a flow leaves the change
table in the operator's database, which they may drop. The kit's changes are additive: a part
without `general=` behaves as before, and `deletes` keeps its class value.
