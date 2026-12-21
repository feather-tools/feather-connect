## Context

Issue #64 (D-06, ADR 0044) is the agreed packaging design; #65 built publishing into the registry
(`openspec/changes/package-registry`). This change, issue #67, installs, withdraws and uninstalls
published versions. Today a worker hosts the folders given to `fcon worker --package`, checked
against a catalog recorded by hand with `fcon catalog record`; that stays until #68, which hosts
installed versions and switches between them. The user approved these choices on 19 and
20-Dec-2026 ("go with your suggestions, keep it as simple and secure as possible").

```mermaid
flowchart LR
  op["Operator or CI<br/>fcon install, withdraw, uninstall"] -- "HTTPS, token" --> api["fcon server<br/>package routes"]
  api -- "version state, install request" --> pg[("Postgres<br/>registry, catalog")]
  worker["fcon worker<br/>supervisor"] -- "claims the request, reads the file and wheels" --> pg
  worker -- "unpacks, then renames into" --> cache[("Worker's cache<br/>FCON_WORKER_CACHE")]
  worker -- "python -m fcon_server.worker.describe<br/>time limit, output cap" --> host["Load check<br/>package code, no secrets"]
  host -- "declarations (untrusted JSON)" --> worker
  worker -- "the answer, as bytes" --> pg
  sched["Scheduler's leader<br/>sweeper"] -- "finishes answered installs" --> pg
```

## Goals / Non-Goals

Goals: install with and without a version; the worker's offline environment build and its cache;
the load check and its untrusted answer; writing the catalog with new flows off; the version
states; withdraw; uninstall and its refusals; `fcon install`, `fcon withdraw`, `fcon uninstall`,
`fcon publish --install`; audit.

Non-goals: hosting installed versions and switching (#68); the switched-on version and its
warning on withdraw (#68); isolating hosts (#66); signatures (#69); a packages page (R7.7).

## Decisions

### 1. A version's environment is a folder of unpacked wheels

The worker reads the version's package file and each library wheel the version links from the
registry (`PostgresStorage`), checks every file's SHA-256 again as it reads, picks for each
library the wheel this machine can load (manylinux for its processor on glibc, musllinux on
musl, else `any`; the lock already holds only wheels CPython 3.14 loads), and unpacks the
project's wheel and those into one folder, as `pip install --target` would: a wheel's files at the
folder's root, its `.data/purelib` and `.data/platlib` too, its scripts, headers and data left out.
No member may leave the folder (no absolute path, no `..`), and a folder holds at most 100,000
files and 4 GB. It is built in a temporary folder of the cache, then renamed into place; when
another worker's rename came first, that folder is used and this one removed. The load check, and
later a host (#68), runs on the worker's own Python with that folder first on `PYTHONPATH`.

Rejected: a virtual environment per version (a second interpreter to set up per version, and
the worker's own Python already has the flow library the contract covers); `uv pip install
--target --offline --no-index --require-hashes` (uv is not in the product's image, so a worker
would need a new binary, and the hashes are checked before unpacking anyway).

### 2. Installing is a request any worker claims

An install adds a row to a new table, `fcon.install_request` (queued, claimed, answered, done),
which any worker claims across tenants, oldest first, with `FOR UPDATE SKIP LOCKED`, a token and
a 15-minute lease by the database's clock, as a connection's test is claimed (run-actions,
decision 3) but by any worker, since installing needs no hosted version. A claim counts its
tries; a lease that ran out is claimed again. At most one open request per version (a unique
index on open requests, written `ON CONFLICT DO NOTHING`).

Rejected: a task in `fcon.task` (a task belongs to a flow, and its kinds' `CHECK` can't be
widened by a migration that only adds).

### 3. The worker answers; the server checks and records

The worker sends back only what it found: the load check's output as bytes (at most 1 MB), or a
refusal of its own (a file or wheel missing or not matching its hash, no wheel for this machine,
code that failed to import, a host that crashed three times). The request is then answered. The
server finishes it: it reads the answer as JSON within the 1 MB cap and a depth of 64, then as
definitions (`fcon_server.catalog.definitions`: every name `<package>.<local name>`), refuses
definitions of another package or version, a name the catalog holds for another package, and a
flow the code switches on (every new flow starts off; R2.3), then records the catalog in the same
transaction as the version becomes installed, as `fcon catalog record` does. A recording the
catalog refuses (the version recorded with other definitions, a kind changed) refuses the
install. Whoever comes first finishes an answered request: the install route while it waits, or
the scheduler's leader in its sweep, every 30 seconds; each locks the request and rechecks it.

Rejected: the worker writing the catalog itself (round 1 asks the server to check the answer;
one place reads the untrusted output, whatever runs workers later).

### 4. A load check that crashes is tried three times

The load check runs `python -m fcon_server.worker.describe <module> <package> <version>` (the
module is the package's name with `_` for `-`, as `fcon new` lays it out) in an empty folder,
with a host's environment (no `FCON_*` variable), a 60-second time limit and its output read up
to 1 MB: past it the process is killed and the install refused. An exit with a status of 1 or more
is the code's own failure and is refused at once, with the last line it wrote (cut to 500
characters). A crash (a signal, the time limit, running out of memory) gives the request back to
be tried again; the third crash, or a fourth claim after a worker died mid-try, refuses the
install, naming the crash (#64 level 3).

Rejected: refusing at the first crash (a worker killed by its machine would refuse a good
version); retrying a code failure (it fails the same way each time).

### 5. Commands go through the API and wait a bounded time

`fcon install <package> [<version>] [--trial] --env <name>` posts to
`/api/v1/packages/<package>/install`; `fcon withdraw` and `fcon uninstall` post to
`/api/v1/packages/<package>/<version>/withdraw` and `/uninstall`, with `reason` (needed where the
environment is protected; installing needs none, as it switches nothing on, round 1). Each needs
an operator or above; a publishing token is refused. Install answers when the install is done,
or after 45 seconds (below the command's 60-second wait for a read) with the state it is in; with
no live worker it says the install waits for a worker. The same command run again shows the state
and waits again; it queues nothing new. `fcon publish --install` publishes, then installs; a
token that may only publish gets the publish's answer and a line saying installing needs an
operator, and the command ends with 0 (the publish, what it was given, worked).

Rejected: commands on the server's machine (CI and operators reach environments through the API).

### 6. "Newest" is Python's version order; trial versions only when asked for

Without a version, the candidates are the package's versions that are published, installing,
installed or refused, never withdrawn or incomplete; the newest by PEP 440's order of the public
version (epoch, release, pre-release, post-release, development release), parsed by the
registry's own small function, as `packaging` is not a dependency. A trial version is one with a
pre-release or development part; it is a candidate only with `--trial`, or when named.

Rejected: the newest published (a version published last may be a fix of an older line).

### 7. A withdrawn version keeps its row; only its bytes go

The version's state carries its lifecycle; `installed_at` (a new column) says whether it is
installed, since a withdrawn version can be installed still. Withdrawing sets the state
withdrawn. When the version is not installed, its file's bytes are removed: its chunks deleted
and its stored file row kept, emptied, since the version's row names it. Then each library wheel
that only versions without a file link is emptied the same way, unless a publish is under way in
the tenant (an incomplete version), which might be about to link it; publishing treats an
emptied library as not kept and stores it again. Uninstalling clears `installed_at` (and returns
the state to published, unless withdrawn), keeps the registry's file so the version can be
installed again, and removes the file's bytes only of a withdrawn version. Uninstalling is
refused while a task of the version is queued, claimed or waiting, naming how many, and while
the version is being installed. Withdraw and uninstall are audited with their reason.

Rejected: deleting the rows (the version's number must stay taken, and the audit and catalog name
it); removing the registry's file at uninstall (the version could then only be installed again
by publishing the same file again, which the registry answers as "already published").

### 8. The worker's cache is keyed by the file's checksum and cleaned by the worker

`FCON_WORKER_CACHE` (default `~/.cache/fcon/environments`) holds one folder per package file,
named by its SHA-256, which also fixes its lock, so it is the same in every tenant. A folder
notes its last use (a file's time, touched when it is built or used). At the worker's start and
every hour, the worker removes each folder whose version is installed in no tenant or that was
unused for 7 days, unless an open install request or an unfinished task of its version needs it
(one statement across tenants).

Rejected: a folder per tenant (the same bytes twice, for no gain, since a folder is fixed by its
checksum); the server telling workers to remove folders (a second message path).

## Threats (security-baseline)

- A viewer, or a leaked CI token, installs or removes versions: the routes need an operator or
  above, and a publishing token may only publish (tests: a viewer's token, a publishing token).
- A hostile package file escapes the cache: no member may name an absolute path or `..`, nothing
  is linked, and the folder's size and count are capped (tests: a wheel with `../`, a bomb).
- A changed byte in the registry is installed: every file's SHA-256 is checked again as the
  worker reads it (test: a library whose chunks were changed).
- Package code reaches the server's secrets at load: it runs in a process of its own with a
  host's environment, no `FCON_*` variable, in an empty folder (test: the environment given).
- Package code hangs, floods or crashes the load check: a time limit, a 1 MB cap on its output,
  three crashes then refused (tests: each).
- A hostile answer claims another package's names, switches a flow on, or exhausts the server:
  the server reads it with caps on size and depth and checks every name (tests: each).
- One tenant installs another's version: every request and version carries its tenant; the claim
  gives the tenant its writes run in (test: the claim's tenant).

## Risks / Trade-offs

- A package whose wheel installs differently than unpacking (a `.pth` file, scripts it needs) is
  not served by this; flow packages are plain wheels, and the load check would refuse one that
  does not import.
- Two workers may build the same folder at once; the second rename loses and is removed.
- Until #68 an install writes the catalog as `fcon catalog record` does, so the catalog's entries
  move to the installed version.

## Migration Plan

One migration that only adds: `fcon.install_request` and `published_version.installed_at`.
Undoing the change leaves them unused.

## Open Questions

None for the build; the points put to the owner are in the comment on #67.
