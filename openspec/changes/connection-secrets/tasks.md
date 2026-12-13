## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [ ] 1.1 A fixture package whose dataset `shop-flows.prices` reads through the connection `erp-prices` (settings: a base address with a code default, a client id without one, a batch size, the secret `erp-api-key`), whose connector's `test` accepts one key and refuses others ("the ERP refused the key"), and whose read logs the key and records whether it got the accepted key and which base address; the stack gives the server and worker `FCON_ENCRYPTION_KEY`; a page object for `fcon connections` (list, show, set, clear, set-secret through standard input, test) and for the audit log and the database scan

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [ ] 2.1 connections "The list shows a connection with a secret not set yet"
- [ ] 2.2 connections "The code's base address is in force and the client id is not set"
- [ ] 2.3 connections "The operator's base address is in force"
- [ ] 2.4 connections "Clearing the operator's base address brings back the code's"
- [ ] 2.5 connections "A batch size in words is refused"
- [ ] 2.6 connections "The API key shows as set, never its value"
- [ ] 2.7 connections "Replacing the API key shows the new change"
- [ ] 2.8 connections "The database never holds the API key in plain"
- [ ] 2.9 connections "Without the key a secret is refused"
- [ ] 2.10 connections "The audit log has the change with its reason"
- [ ] 2.11 connections "A change without a reason is refused"
- [ ] 2.12 connections "The second of two operators is refused"
- [ ] 2.13 connections "A test with the right key works"
- [ ] 2.14 connections "A test with a wrong key says why it failed"
- [ ] 2.15 connections "A read uses the operator's base address and the API key, masked in its log"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 SDK (decisions 1, 6): a connector's `connection`, checked as a name; the catalog writes it only when given (an unchanged checksum for code without one); `test` optional; the host's `test` frame: ok, failed with a masked reason, no test, a setting or secret missing
- [x] 3.2 Sealing (decision 3, ADR 0036): seal and open; another key, another connection, tenant or name refuses to open; key id; no key; `cryptography` added with its ADR, deptry clean
- [x] 3.3 The migration (decision 8): three tables, tenant-first keys and indexes, the secret column in `fcon_server.store.tables`
- [x] 3.4 The service (decisions 2, 4, 5): connections the code names, their fields merged, values in force and sources, set/clear/set-secret, reasons, versions and the unique-constraint race, refusals audited, rights per action (a viewer refused), values of a connection no longer in the code flagged
- [x] 3.5 The test (decision 6): the entry picked, code checked, the host stopped past 60 s, the row added, the last one shown
- [x] 3.6 The worker (decision 7): read and deliver requests carry only their connector's connection's values and secrets; no key or another key leaves the secret out with a warning
- [x] 3.7 The command line (decision 9): `fcon connections` commands, `FCON_ENCRYPTION_KEY` read for commands and workers, `set-secret` from a terminal or standard input, never an argument; problems through the error helper
- [x] 3.8 Logs, tested: one `fcon.connections` line per change, refusal and test, never a secret's value
- [ ] 3.9 Deployment and docs: `deploy/compose.yaml`, `deploy/.env.example`, `docs/deploy.md`, `scripts/worktree_env.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7 rows of #105 (convention 18)
- [ ] 3.10 `openspec validate connection-secrets --type change --strict` before archive
