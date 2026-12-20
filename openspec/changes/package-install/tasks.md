## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 Page objects for installing, withdrawing and uninstalling with `fcon install | withdraw | uninstall` and `fcon publish --install`, for a worker of the environment running or not, for package code that fails or crashes on import, and for what the registry, the catalog and the audit log hold, read from the scenario's database (pages/package_installing.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 package-install: a version is installed with its flow off; installing it again says so
- [ ] 2.2 package-install: an install waits for a worker
- [ ] 2.3 package-install: the newest version not withdrawn is chosen; a trial version only when named
- [ ] 2.4 package-install: code that fails to import is refused; a load that crashes three times is refused
- [ ] 2.5 package-install: a withdrawn version can't be installed; withdrawing in "production" needs a reason
- [ ] 2.6 package-install: an uninstalled version can be installed again; a version with unfinished work stays installed
- [ ] 2.7 package-install: a publishing token publishes, then is told who installs; an operator publishes and installs in one step

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 The migration (adds only): `install_request`, `published_version.installed_at`; the store's table description; the claim, the answered installs' scan and the cache's check across tenants
- [ ] 3.2 Choosing a version: PEP 440's order of public versions, trial versions only when asked for
- [ ] 3.3 The load check's answer read by the server: JSON within 1 MB and a depth of 64, the package's and version's own, every name its own, no flow switched on
- [ ] 3.4 The install service: rights, the states, the request queued once, waiting a bounded time, "waiting for a worker", finishing an answered request and recording the catalog, audit and log
- [ ] 3.5 Withdraw and uninstall: the states, the file's and unused libraries' bytes removed, uninstall refused while work is unfinished; a publish stores an emptied library again
- [ ] 3.6 The worker's environment: the wheel for this machine, unpacking within the folder and its caps, every hash checked, a temporary folder renamed into place
- [ ] 3.7 The load check: a process with a host's environment, a time limit, a cap on its output; a code failure refused, a crash tried again, refused at the third
- [ ] 3.8 The worker's install: the claim, the answer or refusal, the supervisor taking installs before tasks
- [ ] 3.9 The worker's cache: `FCON_WORKER_CACHE`, folders unused for 7 days or of versions installed nowhere removed at start and hourly, unless needed
- [ ] 3.10 The sweeper finishing answered installs
- [ ] 3.11 The API's install, withdraw and uninstall routes; `fcon install | withdraw | uninstall`; `fcon publish --install`

## 4. Completion

- [ ] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [ ] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md` (an install waiting for a worker, an install refused by its load check), `docs/server-commands.md`, `docs/requirements.md` § 7 (R2.3, R2.6, R2.12, R2.13, R2.15, R2.16)
- [ ] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged
- [ ] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [ ] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
