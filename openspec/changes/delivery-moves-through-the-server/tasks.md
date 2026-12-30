## 1. Acceptance

- [x] 1.1 deliveries: the warehouse catches up after it was down (retry through `fcon deliveries`)
- [x] 1.2 deliveries: a failed delivery skipped (through `fcon deliveries`)
- [x] 1.3 deliveries: a failed delivery superseded by a complete read; a version of changes only cannot supersede
- [x] 1.4 deliveries: a set-aside order sent again (through `fcon deliveries send-again`)
- [x] 1.5 approvals: sending a rejected record again asks again
- [x] 1.6 events-and-readiness: the scenario that retries the delivery that failed while the warehouse was down

## 2. The commands

- [x] 2.1 Remove `fcon data retry`, `skip`, `supersede` and `resend`: their arguments, their wrappers, and their tests
- [x] 2.2 Remove what nothing else uses (vulture)

## 3. Completion

- [x] 3.1 The checks for the files touched: ruff, ruff format, pyright strict, vulture, deptry
- [x] 3.2 Docs: `docs/runbook.md`, the CLI reference, the acceptance README, `docs/requirements.md` § 7
- [ ] 3.3 The code review (Codex, up to three rounds; every finding triaged)
- [ ] 3.4 The specs synced and the change archived
