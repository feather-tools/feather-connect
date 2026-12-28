## Context

The connector kit (ADR 0041) and the Postgres connector (issue 121, ADR 0042) set the pattern: a
package object with general streams and operations, a record of changes in the operator's database.
This change builds the same offer on DuckDB, with issue 213's four points as the owner settled them
(26-Dec-2026): writing first, then reading, in one PR; writes by key, by slice or appended,
reversible for 30 days; the file on the worker's machine, opened only while a block is read or
written; the library takes only what both connectors need. ADR 0058 holds the dependency and how
a file is shared; this file holds the rest.

```mermaid
flowchart LR
    flow["flow package<br/>duckdb.operation(&quot;upsert&quot;, table=, key=, deletes=)<br/>duckdb.stream(&quot;table&quot;, table=, key=, cursor=)"] --> pkg["fcon-connector-duckdb<br/>in the package host"]
    pkg --> kit["fcon_sdk.kit.tables<br/>shared with fcon-connector-postgres"]
    pkg -- "opened per block,<br/>file lock" --> file[("DuckDB file<br/>on the worker's machine:<br/>tables, fcon_change")]
    pkg -- "md:&lt;database&gt;,<br/>access token" --> md[("MotherDuck<br/>tables, fcon_change")]
    pkg -. "a read's rows" .-> tmp["temporary DuckDB file<br/>in the host's own folder"]
```

## Goals / Non-Goals

**Goals:** the package (connection, three operations, two streams, the record of changes, reverse,
current values, fetch by key, the self-check); the library's shared parts; a secret that may be
left unset; tests against real DuckDB files.

**Non-Goals:** creating or altering tables; SQL transforms in a flow (#56); DuckLake; a process
that owns the file (ADR 0058); a check against a real MotherDuck account in CI.

## Decisions

### 1. Blocks are written set by set, not row by row

A block's rows go to DuckDB in one statement per step: its columns as lists, cast to the table's
types, then `MERGE INTO` for an upsert, `INSERT` for an append, one `DELETE` or `UPDATE` for
deletes. DuckDB is slow at single-row statements, and with MotherDuck each statement is a call over
the network. `MERGE` needs no index on the key, which analytics tables rarely have, where `INSERT ... ON
CONFLICT` does; MotherDuck's documents describe both. Changes of one key in one block (a record
split by a route) are written in turn, so the last wins, as in Postgres. A table that holds a key
more than once fails the block: its rows can't be told apart, so a reverse could not put them
back. Rejected: the Postgres connector's statement per row.

### 2. A refused row is found by trying again without it

DuckDB has no savepoints: one refused row undoes the whole transaction. So the values that don't
fit their column's type are found first, in one query (`TRY_CAST`), and refused. Then the block
is written whole; when a constraint still refuses it, the transaction is rolled back and the block
is tried in halves until each refused row is found, and the others are written in one transaction at
the end. A block with no refused row costs one try. Rejected: failing the whole block, which breaks
"a refused record is set aside while the rest go on"; committing the halves apart, which breaks
one transaction per block.

A try writes the rows without recording them, since it is undone. The tries end after 2 minutes, and the
block then fails with the first row's reason: the file stays locked while they last, and the hub stops a
block after 15. Blocks past 30 days are removed from the record after the block is committed, on
their own, so that two MotherDuck deliveries that remove the same ones don't refuse each other's rows.

A whole-number column refuses a text with a fraction, which DuckDB would round: two keys, `1.2` and `1.4`,
would become one row.

### 3. A file is opened per block, waited for, never made, and left open to every host user

- **Opening.** A write opens the file, writes one transaction and closes it. A read opens it
  read-only, copies the rows it will give into a temporary DuckDB file in the host's own folder,
  closes it, and gives the blocks from the copy: the rows are of one moment, and the file is free
  while the hub stores them. Rejected: keeping the file open through a read, which blocks every
  writer for as long as the hub takes; reading a page per opening, which runs a query's sums again for
  each page.
- **Busy.** The connector tries for 10 seconds, then raises `Retry`: "the file /data/shop.duckdb is
  busy: python3.14 (process 4711) has it open". The hub's retries follow (6 tries over about half an
  hour), then the delivery fails with that reason and an operator retries it (convention 19). 10
  seconds is inside the self-check's 15 for a line.
- **Missing.** A file that isn't there fails with its path and the machine's name, and is never
  made: with workers on two machines, a made file would split the data without a sign.
- **Users.** Each package host is another user of the machine with private files by default (ADR
  0046). DuckDB keeps a write-ahead log beside the file, and one left by a crash must open for the
  next user, so what DuckDB makes while the file is open gets the file's own permissions. The operator
  opens the file and its folder to the host users once (`docs/deploy.md`).

### 4. The settings say which: `database` is a path or `md:<name>`

`md:` is DuckDB's own way to name a MotherDuck database, so people know it, and no second setting can
disagree with it. The token is a secret of its own, passed in DuckDB's configuration, never in the
address, which could reach a message. MotherDuck is opened for the one database only
(`attach_mode=single`), so a session sees nothing else of the account. A relative path is refused: a
worker's folder is not the operator's. Rejected: two packages (R13.3 needs the same behaviour in both);
a `kind` setting beside the path.

### 5. A secret that may be left unset (the library)

A field declared `fc.Secret | None = fc.Secret("motherduck-token")` is None when it has no value, and the
switch-on checks don't ask for it. A plain `fc.Secret` is refused without a value, as before.
Rejected: a made-up token for a file connection; the token as a plain setting, which would show it.

### 6. The record of changes in DuckDB's own types

ADR 0042's table, with a row's image as a map from column to text, each value DuckDB's own text for
it, cast back on a reverse: exact for decimals, times and nested values, where DuckDB's JSON turns a
decimal into a floating number. A reverse restores, for each key, the image from before the block's first
change of it, so it needs no order of undoing. An appended row is found by every value it had once
added, a default's too, one copy per change, so a row that only looks like it stays. Only columns that change are
set, never the key: DuckDB refuses to set an indexed one of a row another table refers to. Rejected: JSON images; reversing through a copy of the whole file.

### 7. What the library takes: `fcon_sdk.kit.tables`

Only what the Postgres connector had already and this one needs word for word: a table part's key and
change from the flow's options, how a read value is kept, a read's position and look-back, a slice's
values that name columns, how long the record of changes is kept, and how a removed row is named in it. The SQL
stays in each connector: the two databases' differ in every statement. Rejected: a shared SQL layer
or base classes, which would have one user per branch.

### 8. DuckDB held to what the connector needs

For a file: no access to other files or addresses from SQL (`enable_external_access` off), no extension
downloaded or loaded, the configuration locked. Its memory is an eighth of the host's address-space limit and
its threads at most 2: with DuckDB's own defaults (80% of the machine's memory) a host is killed
by its limit, and it takes well over what it is given (measured: sorting 6 million rows took 2.9 of 4 GB
with a quarter and 4 threads, 2.0 GB with these, as fast). MotherDuck needs its extension, which DuckDB downloads, signed, on a host's first use,
and the network; the folder it is kept in must let programs run from it, which the production
setup's folders don't until the operator changes one line (`docs/deploy.md`). The database's instance is let
go with its last connection (`dbinstance_inactivity_ttl=0s`): MotherDuck's documents say it is kept 15
minutes otherwise, and refuses the other side's token meanwhile. `saas_mode` is left off because it also forbids setting the session's time zone to UTC.

## Threats (security-baseline)

- **SQL injection.** Table and column names are quoted by one function, values are parameters. A
  query stream's SQL is the flow's code, trusted like the rest of it, and runs on a file opened
  read-only that can reach nothing else.
- **The token.** A `Secret`, sealed per side, handed to DuckDB's configuration only; never in the
  address, a log or a reason. DuckDB's message is cut to its first line, each value it repeats masked, quoted or bare; a
  message that can repeat one anywhere (a function's refusal of its input) is replaced by our own words.
- **Reads changing data.** A file's read side opens it read-only, whatever the settings. MotherDuck
  has no read-only opening here: the README tells the operator what a token of its own gives.
- **Another package reading the file.** Any package's host on the worker can open a file whose folder
  every host user may enter: a file has no users of its own. The README says so; MotherDuck, with its
  token, keeps packages apart.
- **Planted extension.** DuckDB takes only signed extensions; a file connection takes none.
- **Checklist:** input (quoted names, parameters, checked paths), secrets (sealed, masked), logs
  (no values), limits (memory, threads, a wait that ends), dependencies (ADR 0058).

## Risks / Trade-offs

- MotherDuck is untested until the owner tries it by hand: what depends on it is kept to what its
  documents say (the `md:` address, the token, `MERGE`, transactions in one database).
- A reader can see a slice part replaced between two blocks, as with Postgres.
- A block whose every row breaks a constraint costs about two tries a row, for 2 minutes at most.
- MotherDuck in the production setup needs that one line changed; whether to change it for everyone is the
  owner's to say (it touches ADR 0046's folders).

## Undoing it

The product's database is unchanged. A flow that stops using the package leaves the record of
changes in the DuckDB database, which the operator may drop. The library's changes only add: a
`Secret | None` field was refused without a value before.
