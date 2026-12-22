## Context

Issue #64 (D-06, ADR 0045 point 4) is the agreed design; #65 publishes versions and #67 installs
them (`openspec/changes/package-registry`, `openspec/changes/package-install`). Until now a worker
hosts only the folders given to `fcon worker --package`, and an install moves the catalog's
entries to the version it installed, as `fcon catalog record` does. This change, issue #68,
switches a package between installed versions without a restart. The user approved these
choices on 20-Dec-2026 ("go with your suggestions, keep it as simple and secure as possible").

```mermaid
flowchart LR
  op["Operator or CI<br/>fcon switch, fcon packages"] -- "HTTPS, token" --> api["fcon server<br/>package routes"]
  api -- "checks, then the state row:<br/>switching to 1.3" --> pg[("Postgres<br/>registry, state, catalog")]
  worker["fcon worker<br/>supervisor"] -- "reads its tenant's states,<br/>the versions' files" --> pg
  worker -- "builds into" --> cache[("FCON_WORKER_CACHE")]
  worker -- "load check, then a host<br/>in a free or freed slot" --> host["Host of 1.3"]
  worker -- "first start: takes the switch live<br/>(catalog moved, state at its row version)" --> pg
  worker -- "heartbeat: the versions it hosts" --> pg
```

## Goals / Non-Goals

Goals: the package state row and its rules for concurrent edits; workers hosting installed
versions and starting a switch's target; the switch taking effect; retries, failure after 10
starts, cancel and restart; flows across a switch; the switch-on checks; `first_served_at` and
going back; retries of an uninstalled version; `fcon switch`, `fcon packages`; audit.

Non-goals: a dashboard page (decision 7); switching a package off altogether; isolating hosts
(#66); signatures (#69, which adds its check where decision 5 leaves a seam).

## Decisions

### 1. One state row per package

`fcon.package_state`, one row per tenant and package (made at the package's first switch, written
`ON CONFLICT DO NOTHING`): `live_version_id` (the switched-on version, null before the first switch
takes effect), `target_version_id`, `state` (`none`, `switching`, `failed`), `started_at`,
`failed_starts`, `last_error`, and the row version. A switch, cancel or restart locks the row and
writes it at the row version read; a worker's write (a failed start counted, the switch taken
live) reads it without a lock and writes at the row version it read, so a write that lost a race
is "changed by someone else" and the worker reads again. A new switch replaces one in progress;
withdrawing or uninstalling the target of a switch in progress cancels it in the same
transaction. `published_version.first_served_at` is set when a switch to the version first takes
effect.

Rejected: the state on the version's own row (a switch touches two versions, and "switching to"
belongs to the package, not to either); a row version the command line sends back (the command
reads and writes in one request, so the lock it takes is the read it acts on).

### 2. A worker hosts its tenant's switched-on, target and still-used versions

Every 10 seconds a worker reads its tenant's installed versions that are switched on, the target
of a switch in progress, or still used by an unfinished task, builds each one's environment with
#67's code into `FCON_WORKER_CACHE`, and hosts it (its `site` folder on the host's path, its module
and contract from the registry). A version that no longer needs hosting is dropped once no
unfinished task uses it, so the old version serves the tasks it started. Folders given to
`fcon worker --package` are hosted as before; one wins over a registry version of the same name
and number. The heartbeat writes the versions hosted. The claim takes hosted tasks only of the
worker's own tenant: two tenants may publish the same package and number with different code.

Rejected: hosting every installed version (an environment and hosts for versions nobody runs);
the claim across tenants for hosted tasks, as before (one tenant's task could run another's code
of the same name and number).

### 3. A target "starts" when its code loads and a host of it runs; the first start takes it live

For a switch in progress, a worker builds the target's environment, runs #67's load check in it
(the code imports on this worker, within its time limit), and starts a host in a free slot of its
pool, or in one it frees by stopping an idle host (an idle host runs no task, so no unfinished
task pins it); with neither, the start fails with "no free host slot". The started host is kept
idle for the version's first task. The first worker whose start succeeds takes the switch live in
one transaction, at the state row's version it read: the catalog moves to the target (decision
4), the target becomes the switched-on version, its `first_served_at` is set if unset, and the
state returns to `none`. A worker that lost the race finds the switch done and carries on. A
failed start adds one to `failed_starts` with its error, from any worker; the tenth marks the
switch failed and the old version stays on. Each worker waits 1, 2, 4, 8, then 10 minutes between
its own tries of a target. An operator's restart sets the count to 0.

Rejected: a running process alone as a start (the host imports the package only at its first
task, so it would prove nothing of the code); the scheduler's leader taking switches live (it
can't see which worker has started what without a second message path).

### 4. The catalog's entries follow the switched-on version

Installing keeps the version's definitions in the catalog (its catalog version row, and each
definition tied to its entry: the one of its name, else the one of the name it was renamed from,
else a new entry made outside the code), without moving any entry. The switch taking effect moves
the package's entries to the target: each entry the target declares takes the target's name and
version and is in the code; every other entry of the package leaves the code; a route new to its
dataset starts from the dataset's state (ADR 0034); the unstarted tasks (queued or waiting) of a
flow that left the code are cancelled, ending a run left with none. Flows' on and off are the
operator's values on the entries, so they carry across by name and `renamed_from`, and a new flow,
with no value, is off. `fcon catalog record` keeps and moves at once, as before. New runs, their
tasks and new deliveries take the entries' version, so they use the switched-on version; tasks
already made keep theirs (R2.19).

Rejected: keeping a version's definitions outside the catalog until it is switched on (a second
copy of them, and going back to a version that served needs the catalog's own copy anyway);
moving the entries at install (new runs would use a version nobody switched on).

### 5. The switch-on checks run when the switch is asked for, and name every failure

A switch or restart is refused, naming each failing check at once, when the version is not
installed (or was refused), is withdrawn, is older than the switched-on version (by PEP 440) and
has never served here, or a setting or secret that a connector of its datasets or routes marks
as required, with no default, has no value in the environment's connections. R2.20 both ways: a
flow of the target that will be on (by its entry's value) and waits for another package's
dataset whose producing flow is off or absent, and a switched-on flow of another package that
waits for a dataset the package's flow produces, which the target drops or leaves off, each name
both flows. Switching one flow on checks the same for that flow. Signatures (#69) add one check
to the same list. Switching to the version already switched on cancels a switch in progress and
says it is on.

Rejected: checking when the switch takes effect (the worker has no one to tell; the operator
asked minutes before); checking R2.20 within one package (a package's own flows are switched by
its developer together, and #64 speaks of another package's data).

### 6. A retry of a version no longer installed is refused unless asked to run on the switched-on one

`fcon retry <task>` of a task whose version the registry holds but no longer installs is refused,
naming the version; with `--on-switched-on-version` the task is queued again on the switched-on
version, and the task's audit record shows its version before and after. A version the registry
does not hold (a folder recorded by hand in development) retries as before. New runs, replays
and resends already use the switched-on version (decision 4), so `fcon retry` is the one place.

Rejected: running it on the switched-on version unasked (its code may read the data differently).

### 7. Commands through the API; no dashboard page yet

`fcon switch <package> <version> --env <name> [--reason]`, `fcon switch <package> --cancel` and
`--restart` post to `/api/v1/packages/<package>/switch`; `fcon packages --env <name>` reads
`/api/v1/packages`. Switch, cancel and restart need an operator or above, and a reason where the
environment needs one; listing needs a viewer. A page for packages is R7.7 (M1.1) and takes the
UI route's mockups and verifier, so it waits; the owner is told on #68.

Rejected: commands on the server's machine (CI reaches environments through the API).

## Threats (security-baseline)

- A viewer or a publishing token switches versions: the routes need an operator or above, and a
  publishing token may only publish (tests: a viewer's token, the rights table).
- One tenant's task runs another tenant's code of the same package and number: a worker hosts
  only its tenant's registry versions, and its claim takes hosted tasks only of its tenant (test:
  the claim of another tenant's task).
- Two operators, or two workers, race on one switch: every write is at the state row's version
  read; a loser is refused or reads again (tests: a stale row version, a lost race).
- A withdrawn or unchecked version is switched on: the checks run on the locked rows in the
  switch's transaction (tests: each check).
- A switch to an old version with a known flaw: only a version that served may be gone back to,
  and every switch is audited with who, from and to (tests: never served; the audit record).
- A target that never starts keeps a worker busy: each worker's tries back off to 10 minutes, and
  10 failed starts end the switch (tests: the back-off, the tenth start).

## Risks / Trade-offs

- A new entry made at install is outside the code until a switch takes it in, so an operator
  can't set a new flow's values before the switch.
- A delivery whose task is made again after a switch (a retry of the delivery) uses the
  switched-on version's route, as `fcon catalog record` did before.
- A worker that can't host a version, while another can, leaves its tasks to the other.

## Migration Plan

One migration that only adds: `fcon.package_state` and `published_version.first_served_at`.
Undoing the change leaves them unused.

## Open Questions

None for the build; the points put to the owner are in the comment on #68.
