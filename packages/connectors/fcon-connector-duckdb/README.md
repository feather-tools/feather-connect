# fcon-connector-duckdb

Feather Connect's connector for DuckDB and MotherDuck, shown as "Connector for DuckDB and
MotherDuck": it writes rows into the tables of a DuckDB file, or of a MotherDuck database, and reads
tables and the rows a query gives (issue #213, R13.3). A flow package binds it through the
`fcon.connectors` entry point (ADR 0041).

DuckDB is a database for reports and analysis that lives in one file and needs no server.
MotherDuck is the same database run as a cloud service.

**Support level: alpha.** It is built and tested against DuckDB 2.0 files; no automated test
reaches MotherDuck ([try it by hand](#trying-motherduck-by-hand)). What it offers may still change.

## What it supports

Operations (the write side), each general: the flow names the table and its key.

| Operation | Writes | Deletes | Options |
|---|---|---|---|
| `upsert` | by key: adds the row, or changes the one there | as the flow chose | `table`, `key`, `deletes`, `soft_column` |
| `replace_slice` | makes a slice's rows exactly its records, for a route with `write_mode="replace_slice"` | as the flow chose | the same, and `time_column` |
| `append` | a new row for each change, never changing one, for a route with `write_mode="append"` | skipped | `table`, `key` |

`deletes` is `apply` (the row is removed), `skip` (it is left) or `soft` (it is marked with the
time of the delivery in `soft_column`, `deleted_at` unless named). A block is written in one
transaction; a row DuckDB refuses for its data (a constraint, a type) is set aside with DuckDB's
message, and the block's other rows are written. A slice is matched by the columns named as its
values (a dataset sliced by `store` replaces the rows whose `store` column holds the slice's value);
a slice by day or month also needs `time_column`, the table's column whose time falls in the slice.
The key needs no index: DuckDB matches a block's rows in one pass over the table.

`upsert` and `replace_slice` also say what the table has now for a change (`current`), so an
approval rule compares with the table's own values, whoever changed them; a row marked deleted
counts as gone where `deletes` is `soft`. A delivery can be reversed for 30 days: rows it added are
removed, rows it changed or removed are put back as they were.

Streams (the read side), each general: the flow names what it reads, its key and how change is
found.

| Stream | The flow gives | Reads |
|---|---|---|
| `table` | `table` (`orders` or `reports.orders`), `key`; optional `cursor`, `overlap`, `delete_cap`, `block_size` | the table's rows |
| `query` | `sql`, `key`; the same options | the rows the query gives, read as `SELECT * FROM (<sql>)` |

With `cursor`, a column that grows with each change (such as `updated_at`), each read starts where
the last one stopped, less `overlap`, so a row written late is still read. Without it, each read
reads every row, and a row no longer found becomes a delete (`delete_cap` holds too many). Text,
numbers, decimals, booleans, dates, times with a date and JSON are read as they are; any other type (a
UUID, a time of day, an interval, bytes) as its text. Both streams can also read rows by their keys (`fetch`), for a dataset
told of changes by events that only name the record (`change=fc.Events()`).

The options are the ones the Postgres connector takes, so a flow moves between the two by its
connection and table names.

```python
import fcon_sdk as fc
from fcon_connector_duckdb import package as duckdb

orders = fc.Dataset(
    "orders", duckdb.stream("table", connection="shop-file", table="orders", key="order_id", cursor="updated_at")
)
order_copy = duckdb.operation(
    "upsert",
    connection="shop-file",
    table="reports.order_copy",
    key="order_id",
    deletes="soft",
    soft_column="deleted_at",
)
flow = fc.Flow("order-copy", orders, to=[order_copy])
```

## The connection

Each side, read and write, is set apart:

| Setting | Holds |
|---|---|
| `database` | a file's full path on the worker's machine (`/data/analytics/shop.duckdb`), or a MotherDuck database (`md:shop`) |
| `motherduck-token` | a secret: the MotherDuck account's access token; left unset for a file |
| `change_table` | the record of changes the write side keeps, `main.fcon_change` unless set |

Testing the connection opens each side's database and has each operation write a row to the record
of changes and roll it back. Every call runs in UTC.

### A file

The operator creates the file, its tables and its record of changes; the connector makes none of
them, and a path with no file fails, naming the machine, instead of starting an empty database.

- **One writer at a time.** One program may have the file open for writing, or several for reading,
  never both. The connector opens it only while it writes a block or takes a read's rows out, and
  waits up to 10 seconds for another program to close it. Then the delivery or read is tried again
  later, for about half an hour, and its page names the program that has the file, when the worker
  can see it: one outside the worker's container is "another program". A report that
  keeps the file open holds deliveries up: have it open the file for each query, or read a copy.
- **A worker's own disk.** Every worker that runs the flow must find the file at that path. Use a
  local disk, not a network share: DuckDB's lock can't be relied on there.
- **Permissions.** The worker's package processes read and write the file and its folder:
  `docs/deploy.md`, "A DuckDB file". A file has no users of its own, so any flow package on that
  worker could open it: use MotherDuck, or Postgres, for data that must be kept from another
  package.
- **Its SQL stays in the file.** A query stream reaches no other file, no web address and no
  extension.
- **Memory.** DuckDB is given an eighth of what a package's process may use (`FCON_HOST_MEMORY_MB`),
  then the process's temporary folder, which is in memory too in the production setup (Limits).

### MotherDuck

Set `database` to `md:` and the database's name, and `motherduck-token` to an access token made in
MotherDuck's settings: for the read side, one of an account that may only read, where you have one.
The token is sent to DuckDB apart from the address and is never logged. On a package process's first
use, DuckDB downloads its signed MotherDuck extension, so the worker must reach
`extensions.duckdb.org` and MotherDuck over HTTPS. In the production setup one line must change
first: `docs/deploy.md`, "MotherDuck".

## The record of changes

Every block the write side writes records each change, and the row as it was before, in a table of
the same database, in the same transaction as the rows (ADR 0042). It is what lets a delivery be
reversed, and an append sent again append nothing twice. Changes older than 30 days are removed as
writes go on.

Create it once, as `change_table` names it (when that is set, change the name in the SQL to match).
The SQL ships with the package as `fcon_connector_duckdb/change_table.sql`:

```sql
CREATE TABLE main.fcon_change (
    change_ref VARCHAR PRIMARY KEY,
    delivery_id VARCHAR NOT NULL,
    block_no INTEGER NOT NULL,
    change_no INTEGER NOT NULL,
    target VARCHAR NOT NULL,
    key_column VARCHAR NOT NULL,
    row_key VARCHAR NOT NULL,
    op VARCHAR NOT NULL CHECK (op IN ('written', 'added', 'changed', 'deleted', 'marked', 'appended', 'removed')),
    before MAP(VARCHAR, VARCHAR),
    after MAP(VARCHAR, VARCHAR),
    written_at TIMESTAMPTZ NOT NULL,
    reversed_at TIMESTAMPTZ
);
```

A delivery without it fails before writing anything, saying the record of changes is missing, and
testing the connection says so too.

## Limits

- A read of a file first copies its rows into the package process's temporary folder, so that the file
  is free again while Feather Connect stores them. In the production setup (`deploy/compose.yaml`)
  that folder is in memory: read a large table by a `cursor`, or give the worker the memory.
- While a delivery that replaces a slice runs, someone reading the table can see that slice part
  written: its first block removes the slice's rows, and each block commits on its own.
- `upsert` and `replace_slice` need one row for each key: a delivery that finds several fails, saying
  so. A primary key on the table keeps it so.
- A block in which many rows are refused takes long, since DuckDB undoes the whole block at each
  refused row: the connector finds them by halves, for 2 minutes at most. Then the block fails, saying
  why the first was refused.
- A whole-number column refuses a value with a fraction, instead of rounding it as DuckDB would. A
  decimal column rounds to its own digits.
- DuckDB refuses to change an indexed or list column of a row that another table's foreign key names: such a
  row is set aside, or its reverse fails, also when only another row of the same block changes that column.
- `fetch` needs a key column of numbers, text, a UUID, a date, a time or an enum: a key of another type,
  such as a list, fails it.
- A reverse puts a `VARIANT` column back from its text, so what it held may change type.
- A JSON object or list in a record is given to DuckDB as JSON text: a list or struct column takes it
  where DuckDB can read it as one; a map column doesn't, and the row is set aside.
- `infinity` as a date or time is read as the last day of the year 9999.
- A delivery older than 30 days can't be reversed: its record of changes is gone.
- A query stream's SQL is the flow's own code, run as it is on the read side.

## Trying MotherDuck by hand

No automated test reaches MotherDuck. With an account of your own, once, before a release that
changes this package:

1. In MotherDuck's web page, create a database `fcon_try`, and in it the table and the record of
   changes: `CREATE TABLE order_copy (order_id INTEGER PRIMARY KEY, total DECIMAL(10, 2));`, then the
   SQL above.
2. Make an access token in MotherDuck's settings. Type it only into Feather Connect's own secret
   field: never into a file, a chat or a command.
3. In a project whose flow writes to `order_copy` through this package, set both sides of the
   connection to `md:fcon_try` with the token, and test the connection: every line says OK.
4. Run the flow, and look at `order_copy` in MotherDuck's web page: it has the flow's rows.
5. Reverse the delivery: the rows are gone again.
6. Delete the token and the database.

DuckDB is a trademark of the DuckDB Foundation, and MotherDuck of MotherDuck Corporation; Feather
Connect is not affiliated with or endorsed by either.
