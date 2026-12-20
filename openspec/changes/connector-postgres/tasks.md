## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The shop's database for the scenarios (a page object): a database of its own in the Postgres 18 container, its orders table, a read user and a write user, the record of changes created or not, and questions about what its tables hold (pages/shop_database.py)
- [x] 1.2 A scenario project that installs `fcon-connector-postgres` into the flow package "shop-flows" (as pages/connector_project.py installs the till package), binds its streams and operations through the connection "shop-db", records it, sets both sides, reads, delivers and reverses (pages/postgres_project.py)
- [x] 1.3 The till package of the connector-packages scenarios gains the general stream "report" and the general operation "sheet" (pages/connector_packages.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 connector-packages: a flow names what a general stream or operation reads or writes; the catalog shows it
- [x] 2.2 connector-packages: a general stream without its key is refused at load
- [x] 2.3 connector-packages: the self-check reports a general stream as not tried
- [x] 2.4 postgres-connector: a table read by its changes; order 1003, committed late, read inside the look-back
- [x] 2.5 postgres-connector: a table read whole; the rows a query gives
- [x] 2.6 postgres-connector: rows written by key
- [ ] 2.7 postgres-connector: deletes removed, kept or marked, as the flow chose
- [x] 2.8 postgres-connector: a slice replaced; rows appended
- [x] 2.9 postgres-connector: a delivery reversed; one 31 days old refused
- [ ] 2.10 postgres-connector: a missing record of changes stops a delivery and is named by the test; every operation checked without writing
- [ ] 2.11 postgres-connector: TLS by mode against a database without TLS; a table the read user may not read is named

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit: `general=` and `needs=` on `Stream` and `Operation`, binding a general part with its key and change from the options, the refusal naming what is missing, the self-check's "not tried" for a general stream (design 1)
- [x] 3.2 `Destination.deletes` per instance, its class value kept as the default; the engine and declarations read the instance's (design 2)
- [x] 3.3 The package's workspace member `packages/connectors/fcon-connector-postgres`: `pyproject.toml` (depends on fcon-sdk and psycopg), the `fcon.connectors` entry point, the package object "Connector for Postgres" with its capabilities; the root `pyproject.toml` runs and measures its tests; the import contract still holds
- [x] 3.4 The connection's settings and connecting: TLS modes, `sslrootcert=system`, timeouts, one connection per read or block; errors mapped to `Retry`, `Fail` or a refused row, without Postgres's detail line (design 3, 6)
- [x] 3.5 The sources: `table` and `query`, cursor and full reads, a named cursor in a read-only transaction, blocks of `block_size`, values as Feather Connect keeps them (design 5)
- [x] 3.6 The change table: its SQL, written with each block, pruned past 30 days; `find`; `reverse` (design 7; ADR 0042)
- [x] 3.7 The writers: upsert by key with savepoints per row, deletes apply, skip and soft, replace a slice, append safe to repeat (design 3, 4)
- [x] 3.8 The self-check: `check` signs each side in; each operation's `check_write` writes a probe row to the change table and rolls back
- [x] 3.9 Logs: a failed read or block names the connection, the table and Postgres's message, never a value or a password
- [ ] 3.10 Docs: the package's README (what it supports, its limits, support level, the change table's SQL and size, the read and write users' rights, the trademark notice), `docs/architecture.md` (an outside database), `docs/runbook.md` (the missing change table, a refused right, a TLS refusal), `docs/requirements.md` § 7 (R13.3, R13.14), ADR 0042 accepted

## 4. Completion

- [ ] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package including the new one, pytest with 100% coverage)
- [ ] 4.3 The review, at most three rounds, its findings triaged; the PR body lists what was deliberately not handled
- [ ] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit
