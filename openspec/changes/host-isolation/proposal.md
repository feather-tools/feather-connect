## Why

A package's code runs in a host of its own, with nothing of the server's in its environment
(#45, #53), but every host still runs as the worker's own operating-system user. Package code can
therefore read the worker's process, and with it the worker's database password, and the folders
and processes of every other package on the same worker. Issue #64 (catalogue decision D-06; the
owner, 30-Nov-2026, with review rounds 1 and 2; ADR 0043 point 8) says how hosts are kept apart.
This change, issue #66, builds that part (R2.17, Q-10).

What people get. In the product's image, each running host is its own operating-system user from
a fixed pool, with private working and temporary folders, no capability and no way to gain one,
and limits on memory, processes and open files, so one package can read neither another
package's process or files nor the worker's, and a runaway package stops its own host, not the
worker. Before trusting a machine with it, the owner runs one command that says plainly whether
that machine allows it, and what to do if not. A worker that can't isolate its hosts refuses to
start, naming why, unless the operator turns isolation off on purpose; it then says so in the list
of workers, on every dashboard page an operator sees, and in the audit log. On a developer's
machine hosts run as the developer, as today.

## What Changes

- **The check, first.** `fcon worker --check-isolation` tries, on the machine it runs on, what a
  worker needs: Linux, root, the rights to switch user and group, to hand a folder over and to
  kill a pool user's processes, the
  pool's users, the hosts' folders, and a test host started as a pool user with no capability and
  no way to gain one. It prints each step as passed or not, and ends saying whether hosts can run
  isolated here and, if not, why and what to do. The owner runs it on the deployment host before
  the rest of this change is relied on.
- **The pool of host users.** The image holds users `fcon-host-1` to `fcon-host-N` (N = 8, a
  build argument) and says so in `FCON_HOST_USERS`. Each host takes a free one for its life; no
  two running hosts share one. `FCON_WORKER_TASKS` may not exceed N: the worker refuses to start
  if it does.
- **Each host apart.** The worker starts each host as its pool user, with no extra groups and
  files private by default; the host, first thing, sets "no new privileges", clears every
  capability and sets its limits, before any package code is imported. Each pool user has a
  private folder (its working and temporary folders); before a pool user is given to a new host,
  every process left under that user is killed and its folder emptied. Built environments stay
  the worker's, readable by every host and writable by none.
- **The worker keeps only what it needs.** It runs as root in the image with every capability
  dropped but switching user and group and handing a folder to a pool user; it drops the rest
  itself at start too.
- **Limits.** `FCON_HOST_MEMORY_MB`, `FCON_HOST_PROCESSES` and `FCON_HOST_OPEN_FILES`, with
  defaults, so one package's runaway use stops its host, not the worker.
- **Refusing to start, or running unisolated on purpose.** With a pool, a worker that can't run
  its hosts isolated refuses to start, naming the failed step and what to do, unless
  `FCON_HOSTS_UNISOLATED` is on. Every worker says in its heartbeat how it runs its hosts
  (isolated, unisolated, or as on a developer's machine); `fcon workers` shows it; a worker
  started unisolated writes an audit record saying so, and every page of the dashboard tells an
  operator or above that package code can then read the worker's database password.
- **The standard setup.** `deploy/compose.yaml` runs the worker with exactly those rights, an
  init process, the hosts' folders and the cache of environments it needs.

Not in this change: cutting hosts off the network (a documented M1 limit); keeping one host from
reading another's installed code (environments are not secret: secrets arrive per task); a
container per host.

How we will know it is broken: the worker's start logs its isolation mode once (`fcon.worker`,
with the failed step when it refuses), and each pool user it could not clean before reuse
(`fcon.hosting`, the user and why; that user is not given out again). No new metric or alert;
`docs/runbook.md` gets entries for a worker refusing to start for isolation and for running
unisolated.

## Capabilities

### New Capabilities

- `host-isolation`: on a production worker each package host runs as its own pool user with no
  capability, private folders and limits; the owner checks a machine first; a worker that can't
  isolate refuses to start unless told to run unisolated, which it shows and audits.

### Modified Capabilities

None. (`running-work`'s promise that a package's code is kept apart from the product's database
address and secret key stands; this change adds what holds on a production worker.)

## Impact

- Code: `fcon_sdk.boundary` (the host locks itself down first), `fcon_server.hosting` (the pool
  of host users, starting a host as one, cleaning a user, the check), `fcon_server.worker` (the
  isolation mode at start, the heartbeat's mode, the load check as a pool user), the listing of
  workers and the dashboard's shell (the banner); `fcon_cli` (`fcon worker --check-isolation`,
  the settings, `fcon workers`' column).
- Data: one migration that only adds: the worker's isolation mode, optional.
- Image and setup: the `Dockerfile` (the pool's users, `FCON_HOST_USERS`, the folders),
  `deploy/compose.yaml` (the worker's user and rights, an init, its folders and cache).
- Docs: `docs/deploy.md`, `docs/runbook.md`, `docs/architecture.md`, `docs/requirements.md` § 7
  (R2.17, Q-10); ADR 0044, which amends ADR 0015.
- Undoing it: `FCON_HOSTS_UNISOLATED=on` runs hosts as before, shown and audited; the migration
  only adds.
