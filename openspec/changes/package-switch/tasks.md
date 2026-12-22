## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects for switching with `fcon switch` and `fcon packages`, for package versions that add, drop or wait for flows, for a version's switch state and failed starts, runs and tasks of a version, and what the catalog and the audit log hold, read from the scenario's database (pages/package_switching.py) (written and dry-run checked; runs in CI, which has Postgres 18)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 package-switch: the new version serves once a worker starts it; the old version serves until then (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.2 package-switch: an unfinished run keeps its version (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.3 package-switch: a new flow starts off, the others keep their switch; a flow the version no longer has stops (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.4 package-switch: a version not installed is refused; a secret without a value is refused (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.5 package-switch: a flow waiting for an off flow stays off; a switch that drops a flow others wait for is refused (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.6 package-switch: going back to the version before; a version that never served can't be gone back to (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.7 package-switch: a failed switch is shown and started again (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.8 package-switch: a retry on the switched-on version (written and dry-run checked; runs in CI, which has Postgres 18)
- [x] 2.9 package-switch: switching in "production" needs a reason; a withdrawn version that is switched on is flagged (written and dry-run checked; runs in CI, which has Postgres 18)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The migration (adds only): `package_state`, `published_version.first_served_at`; the store's table description (its database tests run in CI, which has Postgres 18)
- [x] 3.2 The catalog: keeping a version's definitions apart from moving the package's entries; an install keeps only (its database tests run in CI, which has Postgres 18)
- [x] 3.3 The switch-on checks as plain rules: installed, withdrawn, going back, settings and secrets, R2.20 both ways
- [x] 3.4 The switch service: rights, reason, the state row at its row version, a new switch replacing one, cancel, restart, audit and log; the listing (its database tests run in CI, which has Postgres 18)
- [x] 3.5 Withdraw and uninstall: the target of a switch in progress cancelled; uninstalling the switched-on version refused (its database tests run in CI, which has Postgres 18)
- [x] 3.6 Taking a switch live: the catalog moved, dropped flows' unstarted tasks cancelled, `first_served_at`, at the row version read; failed starts counted, failed at the tenth (its database tests run in CI, which has Postgres 18)
- [x] 3.7 The worker: hosting its tenant's versions from the registry, starting a target in a free or freed slot, its back-off, the heartbeat's hosts, the claim bound to its tenant (its database tests run in CI, which has Postgres 18)
- [x] 3.8 Switching one flow on checks R2.20 (its database tests run in CI, which has Postgres 18)
- [x] 3.9 A retry of a version no longer installed: refused, or on the switched-on version when asked (its database tests run in CI, which has Postgres 18)
- [x] 3.10 The API's switch and packages routes; `fcon switch`, `fcon packages`, `fcon retry --on-switched-on-version` (its database tests run in CI, which has Postgres 18)

## 4. Completion

- [x] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md` (a switch that keeps failing, "no free host slot", a package running a withdrawn version), `docs/server-commands.md`, `docs/requirements.md` § 7 (R2.4, R2.5, R2.9, R2.18, R2.19, R2.20, R2.21; R13.6, R13.16)
- [x] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged
- [x] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [ ] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
