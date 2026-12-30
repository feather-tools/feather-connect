## 1. Acceptance

- [x] 1.1 A delivery step runs a worker on the project: time passes, the worker works what is due, then stops
- [x] 1.2 The two killed-part-way scenarios kill a worker
- [x] 1.3 Replay, reverse, dismiss and a record's id go through `fcon deliveries` in the page object
- [x] 1.4 Every scenario that delivered with `fcon data deliver` passes, run by name, spec by spec

## 2. The worker and the server

- [x] 2.1 `FCON_WORKER_RETRY_WAIT`: the first wait before a passing error is tried again
- [x] 2.2 Replay and reverse a delivery, and see and correct a record's id at the destination: moves, API routes, `fcon deliveries` actions

## 3. The commands

- [x] 3.1 Remove `fcon data deliver`, `replay`, `reverse`, `dismiss` and `xref`, their code and tests
- [x] 3.2 Convention 22 in AGENTS.md, ADR 0064, and the test that lists the modules allowed to open the store

## 4. Completion

- [x] 4.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [x] 4.2 Docs: server commands, project commands, architecture, runbook, deploy, acceptance README, `docs/requirements.md` § 7
- [x] 4.3 Acceptance time per shard against 30 minutes
- [x] 4.4 The code review (Codex, up to three rounds; every finding triaged)
- [x] 4.5 The specs synced and the change archived
