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

## 5. Build 11: acceptance

- [x] 5.1 Steps for "A route that replaces whole slices and waits for a parent is refused" and "A set-aside order the warehouse got since is closed as already delivered"

## 6. Build 11: a replacing route with a parent (#202 item 12)

- [x] 6.1 `Route` refuses `slices-with-parent`, with its fix
- [x] 6.2 The switch's readiness lists a version's replacing route with a parent
- [x] 6.3 The code and tests that exist only for the combination go: none found, each is shared (design decision 5)

## 7. Build 11: approvals (#202 items 13 and 14)

- [x] 7.1 `since_approved(clears_absent=)`; the server's approved sending and the engine pass it
- [x] 7.2 A block with records behind a group is shaped again without them before it is judged, in the server's gate and the engine's

## 8. Build 11: Send again (#202 item 10)

- [x] 8.1 A record taken at an open entry's commit closes it as already delivered
- [x] 8.2 Send again is no longer offered for an entry the route has (design decision 8)
- [x] 8.3 A released delivery applied closes what it still retries
- [x] 8.4 `docs/runbook.md` and `docs/requirements.md` § 7

## 9. Build 11: checks

- [x] 9.1 Inner tests of the touched files; the new and changed scenarios by name; static checks
