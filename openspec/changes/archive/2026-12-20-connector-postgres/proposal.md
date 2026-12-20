## Why

The connector kit (#118) exists, but no real connector is built with it yet. Postgres is the
database the product already depends on, and the first flows read from and write to Postgres
databases outside the product (R13.3). This change (issue 121) is the first built-in connector
package, and the small, complete example a contributor reads before writing the next one (Zakya
#123, SAP S4 CPI #124).

What people get. A developer reads a Postgres table, or the rows a query gives, by naming the
table or the query, its key, and how change is found: by a column that grows with each change, or
by reading everything each time. A route writes rows into a table by key, replaces a slice of a
table, or appends rows. A flow chooses, for each write, whether a delete removes the row, is left
alone, or only marks the row. A delivery to Postgres can be reversed. An operator gives the read
side and the write side their own database user, so reads can't change data, and the connection
checks the database's certificate unless the operator turns it off. Testing the connection signs
each side in and checks that the write side can keep its record of changes.

## What Changes

- **The package** `fcon-connector-postgres`, in `packages/connectors/fcon-connector-postgres/`,
  shown as "Connector for Postgres", registered through the `fcon.connectors` entry point (#121
  points 1 and 9; ADR 0041). It depends on the connector kit and psycopg only.
- **The connection**: host, port, database, user, a sealed password and a TLS mode (`disable`,
  `require`, `verify-full`; `verify-full` when not set), set apart for the read side and the write
  side (point 2; R13.20).
- **Two general streams**, `table` and `query`: the flow gives the table or the query, the key,
  and a cursor column with its look-back, or full reads (point 3). The dataset takes the key and
  how change is found from what the flow gave the stream.
- **Three operations**, `upsert` (by key, one transaction per block), `replace_slice` and
  `append`; the flow gives the table and the key (point 4). Each takes the flow's choice of
  delete: remove the row, leave it, or mark it in a column, `deleted_at` unless named (point 5).
  Replacing a slice removes the slice's rows with the delivery's first block (point 6).
- **The change table**: every write records each change, and the row as it was before, in a table
  of the operator's database, in the same transaction as the write. A row Postgres refuses for
  its data is set aside and the block's other rows written, as for any destination; `find` and `reverse` read it,
  and rows older than 30 days are removed as writes go on (point 7; ADR 0042). The package ships
  the SQL that creates it.
- **The self-check**: each side signs in; each operation writes a row to the change table and
  rolls it back; the two general streams are "not tried", since only a flow names what they read
  (point 8). A table a side may not read or write fails its first read or delivery, naming the
  table and the right.
- **The kit learns general streams and operations**: a stream or operation can take its key, and
  a stream how change is found, from the options a flow gives when it binds one, and is refused at
  load when a flow leaves out one it needs. A destination's `deletes` becomes an instance
  attribute, so one operation can delete as the flow chose.

Not in this change: change data capture from the write-ahead log (R3.15, M2); a self-check that
tries each table the recorded flows use (point 8, its own issue); the conformance check (R13.5,
#28); installing the package into a package host (#64).

How we will know it is broken: a read or delivery that fails names the connection, the table and
what Postgres said (never a value of a row or a password), through the task's own failure and log
line; a write the change table refuses fails its block with "the change table is missing" or "may
not be written", naming the table. The self-check's lines show the same. No new metric or alert;
`docs/runbook.md` gets entries for the missing change table, a refused right on a table, and a
TLS refusal.

## Capabilities

### New Capabilities

- `postgres-connector`: a developer reads Postgres tables and queries and writes rows into
  tables through the built-in Postgres package; an operator connects it with one user per side,
  checks it, and reverses what it wrote.

### Modified Capabilities

- `connector-packages`: a package may offer a general stream or operation, for which a flow
  names what it reads or writes, its key and how change is found; leaving out one it needs is
  refused at load, and the self-check doesn't read a general stream.

## Impact

- Code: a new workspace member, `packages/connectors/fcon-connector-postgres` (the package
  object, the connection's settings, the table and query sources, the table writers, the change
  table, the self-check); `fcon_sdk.kit` (general streams and operations; the self-check's
  "not tried" for a general stream); `fcon_sdk.connectors` (`deletes` per instance).
- Data: nothing in the product's database. In the operator's database, the change table, created
  by the operator from the package's SQL.
- Tests: the package's inner tests against the repo's Postgres 18 container, in a database of
  their own; the root `pyproject.toml` runs and measures them. The acceptance scenarios use a
  database in the same container as "the shop's database".
- Docs: the package's README (what it supports, its limits, its support level, the change table's
  SQL, the trademark notice, R13.14 and R13.17); `docs/architecture.md`; `docs/runbook.md`;
  `docs/requirements.md` § 7 (R13.3, R13.14). ADR 0042.
- Size: one PR, likely over the usual 600 lines (owner, 20-Dec-2026, #121 point 10).
- Undoing it: the product's database is unchanged; a flow that stops using the package leaves
  only the change table in the operator's database, which the operator may drop.
