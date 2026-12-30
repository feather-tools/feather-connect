## 1. Acceptance

- [ ] 1.1 A delivery step runs a worker on the project: time passes, the worker works what is due, then stops
- [ ] 1.2 The killed-part-way scenario kills a worker; the one crash-recovery covers is dropped
- [ ] 1.3 Replay, reverse, dismiss and a record's id go through `fcon deliveries` in the page object
- [ ] 1.4 Every scenario that delivered with `fcon data deliver` passes, run by name, spec by spec

## 2. The worker and the server

- [ ] 2.1 `FCON_WORKER_RETRY_WAIT`: the first wait before a passing error is tried again
- [ ] 2.2 Replay and reverse a delivery, and see and correct a record's id at the destination: moves, API routes, `fcon deliveries` actions

## 3. The commands

- [ ] 3.1 Remove `fcon data deliver`, `replay`, `reverse`, `dismiss` and `xref`, their code and tests
- [ ] 3.2 Convention 22 in AGENTS.md, ADR 0064, and the test that lists the modules allowed to open the store

## 4. Completion

- [ ] 4.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [ ] 4.2 Docs: server commands, project commands, architecture, runbook, deploy, acceptance README, `docs/requirements.md` § 7
- [ ] 4.3 Acceptance time per shard against 30 minutes
- [ ] 4.4 The code review (Codex, up to three rounds; every finding triaged)
- [ ] 4.5 The specs synced and the change archived
