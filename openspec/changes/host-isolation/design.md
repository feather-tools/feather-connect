## Context

Issue #64 (D-06, ADR 0044 point 8) is the agreed design. A host already starts with nothing of
the server's in its environment (#45, #53), but runs as the worker's own operating-system user,
so package code can read the worker's process (its environment holds the database password) and
every other host's processes and folders. This change, issue #66, keeps hosts apart on a
production worker. The user approved these choices on 20-Dec-2026 ("go with your suggestions,
keep it as simple and secure as possible"); each is written below with the alternative rejected.

```mermaid
flowchart LR
  owner["Owner<br/>fcon worker --check-isolation"] -- "the same steps" --> probe["The check<br/>(fcon_server.hosting)"]
  worker["fcon worker (root)<br/>CAP_SETUID, CAP_SETGID, CAP_CHOWN, CAP_KILL"] -- "at start" --> probe
  worker -- "heartbeat row: isolation mode;<br/>audit when unisolated" --> pg[("Postgres")]
  worker -- "kills a pool user's processes,<br/>then a process run as that user" --> clean["empties its folder"]
  worker -- "starts as fcon-host-k,<br/>no groups, umask 077" --> host["Host k<br/>no new privileges,<br/>no capability, limits"]
  host -- "reads, never writes" --> cache[("FCON_WORKER_CACHE<br/>environments")]
  host -- "its own" --> folder[("/var/lib/fcon/hosts/fcon-host-k")]
  dash["Dashboard shell"] -- "a live worker unisolated?" --> pg
```

## Goals / Non-Goals

Goals: the check; the pool of host users in the image; starting each host as a pool user with no
capability and no new privileges; private folders, cleaned before reuse; limits; the worker's
rights; refusing to start without isolation in production; `FCON_HOSTS_UNISOLATED` with the
heartbeat's mode, the banner and the audit; the isolation tests; ADR 0045 amending ADR 0015.

Non-goals: cutting hosts off the network (an M1 limit, documented); hiding one host's installed
code from another (environments hold no secret; secrets arrive per task); a container per host.

## Decisions

### 1. The check first: `fcon worker --check-isolation`, the same steps the worker runs at start

The command runs, in order, every step a worker needs, stopping at the first that fails: Linux;
root; holding the rights to switch user and group and to hand a folder over; the pool's users
existing; `FCON_WORKER_TASKS` at most the pool's size; the hosts' folders the worker's alone;
then a test host started as the first pool user, which reports its user, that it holds no
capability and that "no new privileges" is set; then that user lists the cache of environments
(`FCON_WORKER_CACHE`, `/var/cache/fcon/environments` by default with a pool), since every host
imports its code from there, and an isolated start opens the environments already in it to
every host. It prints each step as `ok` or `no`, the reason,
and what to do (fix it, or `FCON_HOSTS_UNISOLATED=on`). A worker runs the same steps when it
starts, so what the check says is what the worker does. The owner runs it on the deployment host
before the rest is relied on (the note for #66); this sandbox is not that host.

Rejected: a script under `scripts/` (not in the image, so not runnable where it matters);
checking the rights alone without starting a test host (a security module or a runtime that
forbids switching users shows only at the first real host).

### 2. "Production" is a worker with a pool: `FCON_HOST_USERS`, set by the image

The image sets `FCON_HOST_USERS=8`, the number of pool users it holds. A worker with it set is a
production worker: it runs its hosts isolated, or refuses to start unless `FCON_HOSTS_UNISOLATED`
is on, and refuses a `FCON_WORKER_TASKS` above it. Without it (a developer's machine) hosts run
as the worker's own user, as today, and the worker says so ("development").

Rejected: `FCON_PROTECTED` (it means every change needs a reason; a production that doesn't
require reasons would run unisolated without a word, and the worker never read it); the
environment's name (free text); finding `fcon-host-1` in the user database (the acceptance suite
can't make users, and an image missing them would silently count as a developer's machine).

### 3. A host is started as its pool user, and locks itself down before any package code

The worker starts each host with `subprocess.Popen(user=, group=, extra_groups=[], umask=0o077,
cwd=<its folder>)`, `HOME` and `TMPDIR` in its folder. The host's entry (`fcon_sdk.boundary`),
first thing, before importing a package: sets its limits from its arguments, sets
`PR_SET_NO_NEW_PRIVS`, clears its ambient capabilities and its capability sets (`capset` through
`ctypes`). A switch to a user other than root already empties the sets; clearing them again is
what keeps a host started by a root worker on a developer's machine capless too. The bounding set
is left: dropping it needs `CAP_SETPCAP`, which a pool user has not, and with no capability held
and no new privileges no `execve` can gain one. The load check of an install and a connection's
test run package code too, and start the same way. Linux only; elsewhere hosts run as today.

Rejected: `preexec_fn` to switch or set limits in the child (unsafe in the worker, which runs
threads); a container or namespace per host (a runtime, against ADR 0015); `setpriv` or `capsh`
(another binary in the image).

### 4. The pool: users and folders in the image; a pool user's processes killed by the worker, its folder emptied by a process run as itself

The `Dockerfile` makes `fcon-host-1` to `fcon-host-N` (uid and gid 20001 up, a group each,
no shell, no home), `N` a build argument, 8 by default, and `/var/lib/fcon/hosts`, root's,
`0755`. At start the worker makes each user's folder there, owned by the user and root's group,
`0770` (root's group is what lets a worker with no `CAP_DAC_READ_SEARCH` make it the host's
working folder), and refuses a base folder that isn't root's or that others can write. A host
takes a free pool user for its life; when every user is taken, an idle host is stopped to free
one. Before a user is given to a new host, and once its host has ended, the worker kills every
process of that user, then a short process started as that user empties its folder and makes its
temporary folder; a user that can't be cleaned is not given out again, and the worker logs why.

The killing is the worker's own (decision 5, amended after review): before a user is given to a
new host, once its host has ended, and to stop a host, the worker sends `SIGKILL` to every
process of that user, finding them in `/proc`, round after round until none is left (bounded; a
user whose processes outlive the rounds goes out of service, logged). Only then does the short
process run as the user, and it only empties the folder and makes its temporary folder: with no
other process of its user alive, nothing can stop, kill or trace it. It, and every host, first
makes itself not dumpable (`PR_SET_DUMPABLE` 0), so a process of the same user can't trace it or
read its memory even where the kernel's ptrace scope allows it. The worker never waits on a pool
host without a time limit: one still running after its kill is waited for on a thread of its own,
and its user is found unclean at its next cleaning.

Rejected: deleting the folder from the worker (another user's files take `CAP_DAC_OVERRIDE` and
`CAP_FOWNER`: two more rights); killing from a process run as the user (review round 3: the
host's own processes, of the same user, can kill or stop it, and the worker then waits for ever);
a new folder per host (the same deletion problem).

### 5. The worker keeps `CAP_SETUID`, `CAP_SETGID`, `CAP_CHOWN` and `CAP_KILL`, and drops the rest itself

`CAP_SETUID` and `CAP_SETGID` switch a host's user and groups; `CAP_CHOWN` hands each pool user
its folder at start; `CAP_KILL` kills a pool user's processes (decision 4). `CAP_KILL` adds no
real power: with `CAP_SETUID` the worker could already become any user and signal its processes.
The worker drops every other capability itself when it starts isolated: from its bounding set
when it holds `CAP_SETPCAP`, then from its own sets, so a worker started with a runtime's default
rights holds no more than these four. It must start them with one thread only, since `capset`
acts on the calling thread alone. In `deploy/compose.yaml` the
worker runs as root (`user: "0:0"`), `cap_drop: [ALL]`, `cap_add` of exactly those four,
`init: true` (reaps a killed host's children, which would otherwise stay as zombies counted
against the pool user's process limit), a memory-backed `/var/lib/fcon/hosts` and a volume for
`FCON_WORKER_CACHE`. It keeps `no-new-privileges:true`: that governs `execve` only, never the
`setuid()` the switch calls. The server's container is unchanged.

Rejected: removing `no-new-privileges` for the worker (not needed, and it is what stops a
set-user-ID program raising a host's rights); `CAP_DAC_OVERRIDE`, `CAP_FOWNER` (decision 4
does without them).

### 6. Limits a host sets on itself: memory, processes, open files

`FCON_HOST_MEMORY_MB` (address space, 4096 by default), `FCON_HOST_PROCESSES` (256) and
`FCON_HOST_OPEN_FILES` (1024), each a whole number from 1 up, passed to the host in its arguments
and set by the host on itself, soft and hard, before any package code. A process limit counts
every process of the user, so it is set only on an isolated host; elsewhere it would count the
worker's or the developer's own. A host out of memory already ends its task as a crash, tried
again (#42).

Rejected: limits set in the child before `exec` (`preexec_fn`, decision 3); control groups
(need delegation from the runtime).

### 7. The mode on the worker's row, written at start; its audit record carries the reason

A worker writes how it runs its hosts, `isolated`, `unisolated` or `development`, on its row when
it starts (an optional column, `isolation`): it never changes in a worker's life, so the
heartbeat that keeps the row live reports it. `fcon workers` shows it, and its JSON gives it. A
worker started unisolated writes its row's audit record with the reason "package hosts run
unisolated (FCON_HOSTS_UNISOLATED)" and logs a warning.

Rejected: writing it at every beat (it never changes); an audit record of its own kind (the row's
own record already says who, when and why).

### 8. The banner: one line in the dashboard's shell, for an operator or above

When a live worker of the tenant (heard from within the list's half minute) runs its hosts
unisolated, every dashboard page shown to an operator or above carries one line above its
heading: "Package code is not isolated: it can read the worker's database password." It is
server-rendered, with no script; the shell asks once per page, through the one rights check (a
new action, operator or above). The UI route's mockups and independent verifier can't run here;
the owner is told on #66.

Rejected: on a workers page only (there is none yet, and an operator may never open it); shown
to every role (a viewer can do nothing about it).

### 9. The isolation tests: marked, run as root in a CI job of their own

Tests that switch users are marked `isolation`: they need root on Linux and the pool users
`fcon-host-1` and `fcon-host-2`, and fail, never skip, without them (as convention 8 says of the
database). The Tests job deselects them; a new job, "Isolation", makes the two users and runs
them with `sudo`. Every line they cover is also covered by unit tests with fakes, so coverage
stays at 100% without them. They prove that host A reads neither host B's `/proc/<pid>/environ`
or `/proc/<pid>/mem`, nor its folder, nor a file of the worker's; that a host holds no
capability and has "no new privileges"; and that a pool user's leftover process and files are
gone before its next host.

Rejected: skipping when not root (a skipped test hides a broken guarantee); running the whole
suite as root (every other test would then run with rights no deployment has).

## Threats (security-baseline)

- Package code in host A reads host B's environment or memory, where B's secrets are: each host
  is its own user, so the kernel refuses `/proc/<pid>/environ` and `mem` (test: the isolation
  tests).
- Package code reads the worker's database password from the worker's process: the worker is
  root and the host is not (test: reading the worker's `environ`, and a root-only file).
- Package code gains rights through a set-user-ID program or file capabilities: no new
  privileges and no capability (test: the test host's status).
- Package code leaves a process or files for the next host of the same user (a planted module
  on its path, a process that watches): its user is cleaned before reuse (test: a leftover
  process and file are gone).
- Package code kills, stops or traces the process that cleans its user, so the worker waits for
  ever, the user is lost, or a leftover survives into the next host: the worker kills the user's
  processes itself, before the cleaning starts, and waits on a host only with a time limit; the
  cleaner and every host refuse tracing (test: a host whose code kills every other process of its
  user is still stopped at its time limit, and its user reused).
- Package code writes into the cache of environments, changing another version's code: the
  cache is the worker's, not writable by a host (test: a write refused).
- One package exhausts the machine: memory, processes and open files are limited per host (test:
  a host over its memory ends as out of memory; the worker goes on).
- An operator runs production unisolated by mistake: the worker refuses; on purpose it is shown
  on every page to an operator and in `fcon workers`, and audited (tests: the refusal, the
  banner, the audit record).
- Not stopped: a host reaching the network (an M1 limit); reading another version's installed
  code (not secret). Both are in the PR's "Deliberately not handled".

## Risks / Trade-offs

- The hosts' folders are memory-backed in the standard setup: a package writing large files uses
  the machine's memory; the memory limit doesn't count it.
- A pool user that can't be cleaned, or whose processes outlive the worker's kills, is out of
  service until the worker restarts; with every user lost the worker can start no host and says
  so in its log.
- Starting a host now starts a short cleaning process first (tens of milliseconds); hosts are
  kept warm between tasks, so this is paid once per host.
- `FCON_HOSTS_UNISOLATED=on` is a switch an operator can leave on; the banner is the reminder.

## Migration Plan

One migration that only adds: `fcon.worker.isolation`, optional (an older worker leaves it
empty). Undoing the change: `FCON_HOSTS_UNISOLATED=on` runs hosts as before, shown and audited;
the column stays unused.

## Open Questions

None for the build. For the owner (comment on #66): run the check on the deployment host; agree
the adversarial review proposed for this security change; the UI route for the banner.
