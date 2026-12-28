## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 The shop's file for the scenarios (a page object): a DuckDB file of its own, its tables, the record of changes created or not, a report program that holds it open, and questions about what its tables hold (pages/shop_file.py)
- [x] 1.2 A scenario project that installs `fcon-connector-duckdb` into the flow package "shop-flows", binds its operations and streams through the connection "shop-file", records it, sets both sides, delivers, reverses and reads back (pages/duckdb_project.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 duckdb-connector: rows written by key
- [x] 2.2 duckdb-connector: deletes removed, kept or marked, as the flow chose
- [x] 2.3 duckdb-connector: a slice replaced; rows appended
- [x] 2.4 duckdb-connector: a delivery reversed; one 31 days old refused
- [x] 2.5 duckdb-connector: a table one flow wrote read back by another; order 1003, written late; the rows a query gives
- [x] 2.6 duckdb-connector: a busy file waited for and named; a missing file never made
- [x] 2.7 duckdb-connector: a missing record of changes stops a delivery; every operation checked without writing; MotherDuck without its token refused
- [x] 2.8 flow-library: settings read without an optional secret

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The library: a `Secret | None` field without a value is None, its schema says so, and the switch-on checks don't need it (design 5)
- [x] 3.2 The library: `fcon_sdk.kit.tables`, taken out of the Postgres connector, whose tests stay as they are (design 7)
- [x] 3.3 The workspace member `packages/connectors/fcon-connector-duckdb`: `pyproject.toml` (fcon-sdk and duckdb), the entry point, the package object "Connector for DuckDB and MotherDuck"; the root `pyproject.toml`, the image's Dockerfile and CI name it
- [x] 3.4 The connection: a file or MotherDuck, the wait for a busy file, a missing file, the file's permissions, DuckDB's limits; errors as `Retry`, `Fail` or a refused row, no value in a message (design 3, 4, 8)
- [x] 3.5 The record of changes: its SQL, written with each block, pruned past 30 days, `find`, `reverse` (design 6; ADR 0042)
- [x] 3.6 The writers: upsert, replace a slice, append, deletes as chosen, refused rows found (design 1, 2); the kit's resend checks
- [x] 3.7 What the table has now (`current`), with the kit's check
- [x] 3.8 The sources: `table` and `query`, by a change column or whole, from a copy; `fetch`; the kit's resume and fetch checks (design 3)
- [x] 3.9 The self-check: each side opens the database; each operation tries the record of changes
- [x] 3.10 Docs: the package's README (what it supports, its limits, the record's SQL, trying MotherDuck by hand, trademarks), `docs/architecture.md`, `docs/deploy.md` (the file's folder on the worker), `docs/runbook.md` (a busy, missing or closed-off file), `docs/requirements.md` § 7 (R13.3, R13.14, R3.34)

## 4. Completion

- [x] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps, HTML report generated; CI runs the full suite
- [x] 4.2 Every end-of-change check of the Python column passes for the files the change touches (ruff, format, pyright strict, vulture, deptry per touched package, the touched tests with 100% coverage of the changed code)
- [x] 4.3 The review, at most three rounds, its findings triaged; the PR body lists what was deliberately not handled (two rounds by independent reviewers in the building session, then two rounds of Codex's review after the hand-over)
- [ ] 4.4 MotherDuck tried once by hand with the owner's account (motherduck-by-hand.md; the owner writes the result on the PR)
- [x] 4.5 Review videos to the Demos folder; the owner's merge word (27-Dec-2026); sync the specs and archive the change as the branch's last commit
