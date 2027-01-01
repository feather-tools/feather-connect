## 1. Acceptance

- [x] 1.1 Steps for "A destination that doesn't say how it writes is refused"; the acceptance projects' routes lose `write_mode`, their destinations say theirs

## 2. Flow library

- [x] 2.1 `Destination.write_mode`; `_check_destination` refuses one without it (`no-write-mode`)
- [x] 2.2 `Route` loses `write_mode`, reads it from its destination; `fanned_out` and the catalog follow
- [x] 2.3 The test destinations and the contract suite say theirs; `Operation.as_json` lists the mode
- [x] 2.4 `dedupe_key` removed (the owner, 1-Jan-2027, option A)

## 3. Connectors and docs

- [x] 3.1 DuckDB, Postgres and HTTP destinations say theirs
- [x] 3.2 Every destination class in tests and examples says its mode
- [x] 3.3 READMEs, docs and `docs/requirements.md` § 7

## 4. Checks

- [x] 4.1 Inner tests of the touched packages; `replace_slice` tests in the engine, the server and the connectors
- [x] 4.2 The new scenario and the changed ones by name
- [x] 4.3 Static checks, coverage, `openspec validate`
