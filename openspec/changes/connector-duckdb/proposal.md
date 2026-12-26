## Why

Small and medium companies want their orders, stock and sales in one place they can query for
reports, without running a database server for it. DuckDB is that place in one file, and
MotherDuck is the same database run as a cloud service. Feather Connect has no way to keep a
flow's data in either, or to read it back (R13.3, "an embedded analytics database"). This change
(issue 213) adds one connector package for both.

What people get. A developer sends a dataset to a DuckDB table by naming the table and its key:
rows are written by key, a slice of the table is replaced, or rows are appended, with deletes
removed, kept or marked, the same choices as for Postgres. A delivery can be reversed for 30
days. A developer also reads a table, or the rows a query gives, back out of DuckDB. An operator
chooses where the data lives in the connection's settings alone: a file on the worker's machine,
or a MotherDuck database with its access token kept as a secret. When another program has the file
open, the delivery waits and tries again, and says which program holds the file, when it can be seen.

## What Changes

- **The package** `fcon-connector-duckdb`, in `packages/connectors/fcon-connector-duckdb/`, shown
  as "Connector for DuckDB and MotherDuck", registered through the `fcon.connectors` entry point
  (ADR 0041). It depends on the connector kit and DuckDB's own Python package only (ADR 0058).
- **The connection**: `database` (a file's full path, or `md:<name>` for a MotherDuck database), the
  secret `motherduck-token`, needed only for MotherDuck, and `change_table`; set apart for the
  read side and the write side (R13.20).
- **Three operations**, `upsert`, `replace_slice` and `append`, and the flow's choice of delete,
  with the options the Postgres connector takes, so a route moves from one to the other by
  changing its connection and table.
- **The record of changes** (ADR 0042), a table in the same database, written with the rows; the
  package ships the SQL that creates it.
- **Two general streams**, `table` and `query`, by a change column with its look-back or whole,
  and a record read again by its key.
- **The file is opened only while a block is written or a read takes its rows out.** A file
  another program holds is waited for 10 seconds, then the hub's own retries take over. A file that
  is not there is never made: the delivery fails, naming the file and the machine.
- **The self-check**: each side opens the database; each operation writes to the record of changes
  and rolls it back.
- **A secret an operator may leave unset.** Today every secret a connection declares must have a
  value, or its work and its package's switch are refused. A field declared `Secret | None` is given
  to the connector as none when no value is set.
- **The library** takes what both database connectors need and neither owns: the general parts'
  key and change, a read's position and look-back, how a value read is kept, and which slice values
  name a column. The Postgres connector uses it and behaves as before (R13.16).

Not in this change: SQL transforms inside a flow (#56); making tables, or adding columns to them;
DuckLake, and DuckDB's own client-server protocol; reading Parquet or CSV files through DuckDB
(object storage, R13.3).

How we will know it is broken: a failed read or delivery names the database, the table and what
DuckDB said, never a row's value or the token, through the task's own failure and log line; a
busy file says which program holds it. The self-check's lines show the same. No new metric or
alert; `docs/runbook.md` gets entries for a busy file, a missing file and a file the worker may
not open.

## Capabilities

### New Capabilities

- `duckdb-connector`: a developer writes a flow's rows into DuckDB tables and reads tables and
  queries back, in a file or in MotherDuck; an operator connects it, checks it, and reverses what
  it wrote.

### Modified Capabilities

- `flow-library`: a connector may declare a secret an operator can leave unset, as a DuckDB file
  needs no MotherDuck token.
- `package-switch`: a version is switched on with such a secret unset.

## Impact

- Code: a new workspace member, `packages/connectors/fcon-connector-duckdb`; `fcon_sdk.kit.tables`
  (what database connectors share), which the Postgres connector now uses; `fcon_sdk.settings` and
  the switch-on checks (a secret that may be left unset).
- Data: nothing in the product's database. In the operator's DuckDB database, the record of
  changes, created by the operator from the package's SQL.
- Tests: inner tests against DuckDB files; the acceptance scenarios use a file as "the shop's
  file". MotherDuck needs a real account: the package's README has the steps to try it by hand.
- Docs: the package's README; `docs/architecture.md`; `docs/deploy.md` (a folder for the file on
  the worker); `docs/runbook.md`; `docs/requirements.md` § 7 (R13.3, R13.14, R3.34). ADR 0058.
- Size: one PR, over the usual 600 lines, as the Postgres connector was.
- Undoing it: nothing in the product changes; a flow that stops using the package leaves only the
  record of changes in the operator's database, which the operator may drop.
