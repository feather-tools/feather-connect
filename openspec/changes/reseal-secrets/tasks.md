## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page object for the key's change and the command (pages/secrets_key.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 secrets-key: every secret moves; moving again finds nothing left
- [x] 2.2 secrets-key: the secret shows as before; one no key opens is named
- [x] 2.3 secrets-key: audited once, no secret or key anywhere; refused without a key

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The key: whether a hash is the previous key's of a value (`connections.sealing`)
- [x] 3.2 The rows found across tenants; every `*key_id` column of the schema is one of them
- [x] 3.3 A row: gone, replaced meanwhile, moved from another place, under a lost key; two tenants
- [x] 3.4 The tokens and the refresh token's hash; a sign-in under way keeps its new refresh token
- [x] 3.5 Stopped half way and run again; sealed under the old key meanwhile; the audit record
- [x] 3.6 The command: its words, exit codes and problems; the administrator's right; the audit log's name for it

## 4. Completion

- [ ] 4.1 The end-of-change checks for the files touched: ruff, pyright strict, vulture, deptry; the full suite runs in the merge queue
- [x] 4.2 Docs: `docs/runbook.md`, `docs/deploy.md`, `docs/server-commands.md`, `docs/architecture.md`, `AGENTS.md` conventions 11, 12, 14
- [ ] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged
- [x] 4.4 The review videos of the new scenarios
- [ ] 4.5 `docs/requirements.md` § 7 (R10.14) and the change archived, after the owner's OK
