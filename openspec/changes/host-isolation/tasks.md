## 0. First, the check the owner runs

- [x] 0.1 `fcon worker --check-isolation`: the steps of design decision 1, each printed `ok` or `no` with its reason and what to do; the owner's note for #66 (how to run it on the deployment host, what each answer means)

## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 Page objects for a machine with a pool of host users the worker can't switch to, the isolation check, a worker refusing to start or started unisolated, the mode in `fcon workers`, the audit record, the dashboard's warning, and a read that uses too much memory (pages/host_isolation.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 host-isolation: the check says why a machine can't keep hosts apart
- [ ] 2.2 host-isolation: the standard setup's worker keeps its hosts apart
- [ ] 2.3 host-isolation: a worker that can't switch users does not start; more tasks at once than pool users
- [ ] 2.4 host-isolation: a worker started unisolated says so; the dashboard warns
- [ ] 2.5 host-isolation: a developer's worker runs hosts as the developer
- [ ] 2.6 host-isolation: a read that uses too much memory is stopped alone

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The host locks itself down first: limits from its arguments, no new privileges, capabilities cleared (Linux; elsewhere as today)
- [x] 3.2 The pool of host users: taking a free one, cleaning it as itself before reuse and after its host, a user not cleaned never given out, an idle host stopped to free one
- [x] 3.3 Starting a host, a load check and a connection's test as a pool user, in its folder, with its limits
- [x] 3.4 The worker's start: the mode from `FCON_HOST_USERS` and `FCON_HOSTS_UNISOLATED`, the steps, the folders made, its own rights dropped, the refusal; the settings and their problems
- [x] 3.5 The migration (adds only): `fcon.worker.isolation`; the row written at start, its audit record's reason; the listing and `fcon workers`
- [x] 3.6 The banner in the dashboard's shell, for an operator or above, through the rights check
- [x] 3.7 The isolation tests (marked, root on Linux, never skipped): A can't read B's process or folder nor the worker's files; no capability, no new privileges; leftovers gone before reuse; the CI job
- [ ] 3.8 The image and the standard setup: the pool's users, `FCON_HOST_USERS`, the folders; the worker's user, rights, init, folders and cache

## 4. Completion

- [ ] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [ ] 4.2 Docs: `docs/deploy.md`, `docs/runbook.md` (a worker refusing to start for isolation; running unisolated), `docs/architecture.md`, `docs/requirements.md` § 7 (R2.17, Q-10)
- [ ] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged; an adversarial review proposed to the owner (security)
- [ ] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [ ] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
