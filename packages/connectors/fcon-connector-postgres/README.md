# fcon-connector-postgres

Feather Connect's connector for Postgres, shown as "Connector for Postgres": it reads Postgres
tables and the rows a query gives, and writes rows into tables (issue #121, R13.3). A flow
package binds it through the `fcon.connectors` entry point (ADR 0041).

**Support level: alpha.** It is built and tested against Postgres 18; what it offers may still
change.

## What it supports

Streams (the read side), each general: the flow names what it reads, its key and how change is
found.

| Stream | The flow gives | Reads |
|---|---|---|
| `table` | `table` (`orders` or `shop.orders`), `key`; optional `cursor`, `overlap`, `delete_cap`, `block_size` | the table's rows |
| `query` | `sql`, `key`; the same options | the rows the query gives, read as `SELECT * FROM (<sql>) AS q` |

With `cursor`, a column that grows with each change (such as `updated_at`), each read starts
where the last one stopped, less `overlap`, so a row committed late is still read. Without it,
each read reads every row, and a row no longer found becomes a delete (`delete_cap` holds too
many). A read runs in a read-only, repeatable-read transaction through a server-side cursor,
`block_size` rows a block (500 unless set). Text, numbers, decimals, booleans, dates, times and
JSON are read as they are; any other type (a UUID, an interval, bytes) as its text.

Both streams can also read rows by their keys (`fetch`), for a dataset told of changes by events that
only name the record (`change=fc.Events()`): each row comes as it is now, and a key with no row is a
delete. An error is never taken for a missing row. An index on the key column keeps it fast. The key
column holds numbers, text, a uuid, a date, a time or an enum, or a domain over one of those; a key
of another type, such as `jsonb` or an array, fails the fetch, since its text may not cast back to the
same value. A write's approval check reads a key of any type.

Operations (the write side), each general: the flow names the table and its key.

| Operation | Writes | Deletes | Options |
|---|---|---|---|
| `upsert` | by key: adds the row, or changes the one there | as the flow chose | `table`, `key`, `deletes`, `soft_column` |
| `replace_slice` | makes a slice's rows exactly its records, for a route with `write_mode="replace_slice"` | as the flow chose | the same, and `time_column` |
| `append` | a new row for each change, never changing one, for a route with `write_mode="append"` | skipped | `table`, `key` |

`deletes` is `apply` (the row is removed), `skip` (it is left) or `soft` (it is marked with the
time of the delivery in `soft_column`, `deleted_at` unless named; a record that comes back
clears the mark, unless it sets that column itself). A block is written in one
transaction; a row Postgres refuses for its data (a constraint, a type) is set aside with
Postgres's message, and the block's other rows are written. A slice is matched by the columns
named as its values (a dataset sliced by `store` replaces the rows whose `store` column holds the
slice's value); a slice by day or month also needs `time_column`, the table's column whose time
falls in the slice.

`upsert` and `replace_slice` also say what the table has now for a change (`current`), so an
approval rule compares with the table's own values, whoever changed them. A block's rows are read
by key in one read-only query, without waiting for a lock; only the fields the change carries are
given, and a row marked deleted counts as gone where `deletes` is `soft`. An `append` is compared
with the last value sent instead: its table may have many rows of one key.

A delivery can be reversed for 30 days: rows it added are removed, rows it changed or removed are
put back as they were.

```python
from datetime import timedelta

import fcon_sdk as fc
from fcon_connector_postgres import package as postgres

orders = fc.Dataset(
    "orders",
    postgres.stream(
        "table",
        connection="shop-db",
        table="shop.orders",
        key="order_id",
        cursor="updated_at",
        overlap=timedelta(minutes=10),
    ),
)
order_copy = postgres.operation(
    "upsert",
    connection="shop-db",
    table="reporting.order_copy",
    key="order_id",
    deletes="soft",
    soft_column="deleted_at",
)
flow = fc.Flow("order-copy", orders, to=[order_copy])
```

## The connection

Each side, read and write, is set apart: `host`, `port` (5432), `database`, `user`, the secret
`password`, `tls_mode` and `change_table`. `tls_mode` is `verify-full` unless set: the
database's certificate is checked against the machine's trusted authorities (the file
`SSL_CERT_FILE` names, else the system's: the `ca-certificates` package on Debian) and the
host's name. Windows keeps its authorities in a store, not a file: there, set `SSL_CERT_FILE` to
a file of them. Every call runs in UTC, whatever the server's or the user's time zone.
`require` uses TLS without that check; `disable` uses none. Testing the connection signs each
side in and has each operation write a row to the record of changes and roll it back.

The rights each side's user needs:

- **The read side**: `CONNECT` on the database, `USAGE` on the schemas, and `SELECT` on the
  tables read, nothing more. Reads run read-only whatever the user may do, but a user that may
  only read keeps it so (R13.20).
- **The write side**: `CONNECT`, `USAGE` on the schemas, and `SELECT`, `INSERT`, `UPDATE` and
  `DELETE` on the tables it writes and on the record of changes.

## The record of changes

Every block the write side writes records each change, and the row as it was before, in a table
of your database, in the same transaction as the rows (ADR 0042). It is what lets a delivery be
reversed, and an append sent again append nothing twice. Changes older than 30 days are removed
as writes go on. Each change takes about 360 bytes with its indexes, plus the row as it was, as
JSON.

Create it once, as a user that may create tables, as `change_table` names it
(`public.fcon_change` unless set: when it is set, change the name in the SQL to match), and let the
write side's user write it. The SQL ships with the package as
`fcon_connector_postgres/change_table.sql`:

```sql
CREATE TABLE public.fcon_change (
    change_ref text PRIMARY KEY,
    change_no bigint GENERATED ALWAYS AS IDENTITY,
    delivery_id text NOT NULL,
    block_no integer NOT NULL,
    target text NOT NULL,
    row_key jsonb NOT NULL,
    op text NOT NULL CHECK (op IN ('written', 'added', 'changed', 'deleted', 'marked', 'appended', 'removed')),
    before jsonb,
    after jsonb,
    written_at timestamptz NOT NULL,
    reversed_at timestamptz
);
CREATE INDEX fcon_change_delivery ON public.fcon_change (delivery_id, block_no);
CREATE INDEX fcon_change_written ON public.fcon_change (written_at);

GRANT SELECT, INSERT, UPDATE, DELETE ON public.fcon_change TO <the write side's user>;
```

A delivery without it fails before writing anything, saying the record of changes is missing,
and testing the connection says so too.

## Limits

- While a delivery that replaces a slice runs, someone reading the table can see that slice part
  written: its first block removes the slice's rows, and each block commits on its own.
- `verify-full` checks the certificate against the machine's trusted authorities only: a
  database whose certificate comes from a private authority uses `require` until a setting for
  its certificate is added.
- `upsert` and `replace_slice` need a unique index on the key; without one a delivery fails,
  saying so.
- A JSON object or list in a record is written as JSON: an array column is not written.
- A delivery older than 30 days can't be reversed: its record of changes is gone.
- No change data capture from the write-ahead log (R3.15).
- A query stream's SQL is the flow's own code, run as it is on the read side.

Postgres and PostgreSQL are trademarks of the PostgreSQL Community Association of Canada;
Feather Connect is not affiliated with or endorsed by it.
