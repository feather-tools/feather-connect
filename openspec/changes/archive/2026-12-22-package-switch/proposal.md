## Why

An installed version (#67) can't run yet: nothing says which version of a package serves, and the
catalog still moves to whatever was installed last. Issue #64 (catalogue decision D-06; the owner,
30-Nov-2026, with review rounds 1 and 2) says how a package moves from one version to another
without a restart. This change, issue #68, builds that part (R2.4, R2.5, R2.18, R2.19, R2.20,
R2.21).

What people get. An operator switches a package to an installed version with one command. The
version before it keeps serving until a worker has started the new one, so nothing stops and no
run is lost; runs already started finish on the code they started on. Each flow keeps its on or
off across the switch, a flow new in the version starts off, and a flow the version no longer has
stops. A version that is not ready (not installed, a setting or secret without a value,
withdrawn, or a flow it needs from another package switched off) is refused, naming each check.
Going back is a switch to an older version, allowed only to one that has served here. A switch
that keeps failing to start is shown as failed with its last error, and the old version stays on.

## What Changes

- **Switch.** `fcon switch <package> <version> --env <name> [--reason]` asks to switch the package
  to the version; `fcon switch <package> --cancel` cancels a switch in progress, and
  `fcon switch <package> --restart` starts a failed one again. A new switch replaces one in
  progress. Each is audited: who, which package, from which version to which.
- **The switch takes effect once a worker has started the version.** Every worker builds the
  target's environment from the registry and starts a host of it in a free host slot, or one it
  frees by stopping an idle host; the first to start it switches the package. Until then the
  package shows "switching to 1.3" and the old version serves. A start that fails is counted;
  each worker waits longer between its tries (1, 2, 4 … at most 10 minutes); after 10 failed
  starts the switch is failed, with its last error, and the old version stays on.
- **Workers host installed versions.** A worker hosts the switched-on version of each of its
  environment's packages, the target of a switch, and any installed version that unfinished work
  still uses, and says which in its heartbeat. Folders given to `fcon worker --package` are hosted
  as before.
- **The catalog follows the switched-on version.** Installing keeps the version's definitions;
  the switch taking effect moves the package's flows, datasets and routes to them. Flows keep
  their on or off, matched by name or the name they were renamed from; a new flow starts off; a
  flow the version no longer has stops, and its work not yet started is cancelled. New runs and
  their tasks use the switched-on version; runs, tasks and deliveries already made keep theirs.
- **The switch-on checks.** Installed, not withdrawn, every setting and secret its connections
  need has a value, and, both ways, no switched-on flow left waiting for another package's data
  from a flow that is off or gone (R2.20; also checked when one flow is switched on). Going back
  only to a version that has served here (R2.21). Signatures (#69) add their check here.
- **Retries of a version no longer installed** are refused, naming the version;
  `fcon retry <task> --on-switched-on-version` runs it on the switched-on version, and its audit
  record says so.
- **Seeing it.** `fcon packages --env <name>` lists each package's switched-on version and
  checksum, the switch in progress or failed, and a switched-on version that was withdrawn. A
  viewer may list; switching, cancelling and restarting need an operator or above.
- **Withdraw and uninstall** of the target of a switch in progress cancel it; uninstalling the
  switched-on version is refused.

Not in this change: a dashboard page for packages (R7.7, with the UI route's mockups and
verifier; the owner is told on #68); switching a package off altogether; isolating hosts (#66);
signatures and promotion (#69).

How we will know it is broken: one `fcon.registry` line per switch asked, cancelled, restarted or
refused (tenant, package, from, to, request id), and one `fcon.worker` line per start of a
target (its outcome and time), per failed start counted and per switch taken live. No new
metric or alert; `docs/runbook.md` gets entries for a switch that keeps failing, "no free host
slot", and a package running a withdrawn version.

## Capabilities

### New Capabilities

- `package-switch`: an operator switches a package to an installed version, which takes effect
  once a worker has started it, with the checks before it and going back only to a version that
  served.

### Modified Capabilities

None. (Installing still records what a version declares with every new flow off; what changes is
when the catalog's entries move to it, which this change's specs promise.)

## Impact

- Code: `fcon_server.registry` (the state row, switching, the checks, the listing; withdraw and
  uninstall), `fcon_server.catalog.recording` (keeping a version's definitions apart from moving
  the entries), `fcon_server.worker` (hosting installed versions, starting a target, its tries,
  the heartbeat's hosts, the claim bound to the worker's tenant), `fcon_server.catalog`'s switch
  of one flow (R2.20), the retry of a task, the API's package routes; `fcon_cli` (`fcon switch`,
  `fcon packages`, `fcon retry --on-switched-on-version`).
- Data: one migration that only adds: the package state table and the version's first-served
  time.
- Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`,
  `docs/requirements.md` § 7 (R2.4, R2.5, R2.9, R2.18, R2.19, R2.20, R2.21; R13.6 and R13.16).
- Undoing it: the migration only adds; with no package switched on, nothing the previous release
  reads changes.
