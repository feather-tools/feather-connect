## Why

A published version (#65) is kept, but nothing can use it yet: the catalog is still recorded by
hand with `fcon catalog record`. Issue #64 (catalogue decision D-06; the owner, 30-Nov-2026, with
review rounds 1 and 2) says how a version is installed, withdrawn and uninstalled. This change
(issue #67) builds that part (R2.3, R2.6, R2.12, R2.13, R2.15, R2.16).

What people get. An operator installs a published version with one command; a worker builds its
environment from the registry alone, with no index and every hash checked, loads the package in a
host of its own, and the server writes its catalog with every new flow switched off. A version
whose code does not load is refused, naming the check, what is wrong and the fix, and can't be
used. A bad version can be withdrawn, so no install picks it by mistake, and a version no longer
wanted can be uninstalled, keeping its history.

## What Changes

- **Install.** `fcon install <package> [<version>] [--trial] --env <name>` installs a published
  version. Without a version it takes the newest one not withdrawn, by Python's version order
  (PEP 440); trial versions such as 1.4rc1 only when named or with `--trial`. The answer shows
  the version, its checksum and who published it, and the audit log records them. Installing an
  installed version again says so. With no worker running, the answer says the install waits for
  a worker. The command waits a bounded time for the outcome; past it, it says the version is
  still installing, and the same command shows its state later.
- **The worker builds and loads.** Any worker takes an install: it reads the version's file and
  its libraries from the registry, checks every hash, unpacks the wheels into a folder of its
  cache, built in a temporary folder and renamed into place, and imports the package in a host
  with a time limit and a cap on its output. It sends back what the package declares. A host
  that crashes three times ends the install as refused, naming the crash.
- **The server checks and records.** The worker's answer is untrusted: the server reads it as
  JSON within caps on size and depth, refuses a name that is not under the package's own name or
  belongs to another package, and a flow the code switches on, then writes the catalog as
  `fcon catalog record` does. A new flow starts switched off.
- **Version states.** A version is incomplete, published, installing, installed, refused or
  withdrawn, as #65 set them out.
- **Withdraw.** `fcon withdraw <package> <version> --env` (with `--reason` where the
  environment needs one): an install without a version skips it, and it can't be installed. Its
  file is removed unless it is installed; its entry stays. A library no kept version uses goes.
- **Uninstall.** `fcon uninstall <package> <version> --env` (with `--reason` where needed): only
  when no unfinished task uses it, else refused naming what does. Workers remove its
  environments; its catalog, runs, data versions and audit stay; it can be installed again
  unless withdrawn.
- **The worker's cache.** `FCON_WORKER_CACHE` (default `~/.cache/fcon/environments`): an
  environment unused for 7 days, or of a version no longer installed, and needed by no unfinished
  work, is removed when the worker starts and every hour.
- **Publish and install in one step.** `fcon publish --install` publishes, then installs; with a
  token that may only publish, it says the version is published and that installing needs an
  operator.
- **Who may.** Installing, withdrawing and uninstalling need an operator or above.

Not in this change: hosting installed versions and switching between them (#68; workers still
host the folders given to `fcon worker --package`, and an install writes the catalog as
`fcon catalog record` does); isolating hosts (#66); signing and promotion (#69); a dashboard page
for packages (R7.7).

How we will know it is broken: one `fcon.registry` log line per install, refusal, withdrawal
and uninstall (tenant, package, version, checksum, outcome or the check that failed, request id;
never a token), and one `fcon.worker` line per environment built or removed and per load check
(its time, its outcome). No new metric or alert; `docs/runbook.md` gets entries for an install
waiting for a worker and an install refused by its load check.

## Capabilities

### New Capabilities

- `package-install`: an operator installs, withdraws and uninstalls package versions of the
  registry; a worker builds and loads them, and the server records what they declare.

### Modified Capabilities

None. (`fcon publish --install` is a promise of installing, so it is in `package-install`.)

## Impact

- Code: `fcon_server.registry` (choosing a version, installing, checking the load check's answer,
  withdrawing, uninstalling), `fcon_server.worker` (the install's claim, the environment cache,
  the load check), the API's package routes, the sweeper's job finishing answered installs;
  `fcon_cli` (`fcon install`, `fcon withdraw`, `fcon uninstall`, `fcon publish --install`,
  `FCON_WORKER_CACHE`).
- Data: one migration that only adds: the install request table, and the version's installed
  time.
- Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`,
  `docs/requirements.md` § 7 (R2.3, R2.6, R2.12, R2.13, R2.15, R2.16).
- Undoing it: the migration only adds; no version is installed before it.
