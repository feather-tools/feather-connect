## Context

Issue 271's design was agreed with the owner on 30-Dec-2026; the plan that closed its gaps was
approved the same day (the issue's first comment). The server already publishes, installs and
switches a version through its API. It starts a run only from a dashboard form, and no route shows
what a run did.

```mermaid
flowchart LR
    dev["fcon dev orders-sync"] -->|1 this machine?| dev
    dev -->|2 protected? a worker?| status["GET /status"]
    dev -->|3 a stamped copy| build["fcon build"]
    build -->|4| publish["publish, install, switch"]
    publish -->|5| start["POST /flows/⟨flow⟩/runs"] --> run_now["dashboard.actions.run_now"]
    button["Run now"] --> run_now
    dev -->|6 until it is over| shown["GET /runs/⟨id⟩"]
```

## Goals / Non-Goals

**Goals:** one command from a changed file to what each destination received; no second way to run a
flow; nothing it does can reach a shared server.

**Non-Goals:** removing `fcon run` (the next pull request); running without Docker on Windows; a run
started from the command line on any other server.

## Decisions

### 1. The command is `fcon dev <flow> [--env dev] [--timeout 300] [--bundle] [--json]`

`--env` names the server as every server command does and is `dev` unless told. Each wait (the
install, the switch, the run) ends after `--timeout` seconds with what it was waiting for and where to
look (convention 19). It answers in the project commands' form, with the fields `fcon run` gives, so a
program that reads one reads the other.

Rejected: `fcon run --env`. The name would keep meaning "in memory" for people who know it, and the
next pull request removes it.

### 2. Each try is a version of its own: `<version>.post<UTC time>`

A published version never changes, so a try needs a new one. The command copies the project to a
scratch folder, stamps the copy's `pyproject.toml`, and builds there; the project's files and `dist/`
stay as they are. The stamp is a post-release because a switch refuses a version older than the one
on that has never served, and `0.1.0.dev1` is older than `0.1.0`.

Left out of the copy: what a template's copy leaves out (`.venv`, `dist`, caches, private `.env`
files), `.git`, DuckDB files, and top-level files over 10 MB. A source given by a relative path in
`pyproject.toml` is made absolute, so it is still found.

A library of the project's uv workspace is refused, as the copy is outside it.

Rejected: changing the version in place and putting it back. A try stopped halfway would leave the
project changed. Rejected: letting a development server replace a published version. It would weaken
what every other server relies on.

### 3. The API starts a run through `actions.run_now`, and shows one run whole

`POST /api/v1/flows/{flow}/runs` calls the service the Run now button calls, so the right (an
operator's), the reason in a protected environment, a flow over a table of slices, and the audit stay
in one place. `GET /api/v1/runs/{id}` gives the run, its counts, and each route's deliveries,
set-aside records and holds, at most 50 of each with how many there are; for an operator, as the
delivery routes are. A delivery belongs to a run when a read task of the run read its version.

Beside its own, a route shows its `others`: deliveries of other runs that are not finished, and those
that gave a route new in the run's version its whole state. A try reads only what changed, so without
them a second try after a failed delivery would find nothing to send and call the flow fine while the
destination still lacks the records. For the same reason it shows every record set aside or waiting on
the route, each marked when it is the run's. The command waits for the others too, and reports each failed one
as an error. It also shows work being tried again with its last error, so a wait that runs out says why.

It says `is_over` when the run has ended and none of its deliveries can still move by itself: each is
applied, skipped, superseded, reversed, lost, failed, held, or waiting behind one that failed or is held.

Rejected: the command piecing this together from the runs and deliveries lists. It would guess which
deliveries are the run's.

### 4. Both sides refuse a shared server

The command refuses an address that is not this machine before it sends anything, with the check
that decides where plain http may go. It then reads `protected` from `GET /status` and stops before it
builds. The server refuses too: a switch and a run there need a reason, and the command never sends
one. So a changed command still switches and runs nothing on a protected server.

Rejected: a route of its own that says whether development is allowed. The status already says it.

### 5. The local hub is a profile of the development `compose.yaml`

`docker compose --profile hub up -d --build` starts the upgrade step, a server on `127.0.0.1:8088` and
a worker beside the development Postgres, with the image and the worker's rights of
`deploy/compose.yaml`. It has a database of its own, `feather_hub`, so a checkout's own server and
tests never meet its data. Its two keys come from the checkout's `.env`; without them it does not
start. It is not protected and takes plain http sign-in addresses, for simulated systems.

Rejected: a worker run from the checkout. On Windows it can't load a library built only for Linux,
which is all a package file carries.

## Threats

- **A run started with a token**: `RUN_FLOWS`, an operator's right, is checked before the body is
  read; the audit record names the token's user; a protected environment needs a reason.
- **What a run shows**: records' keys and a destination's reasons, which the delivery routes already
  show an operator; never a record's values. Another tenant's run is not found.
- **A project that names a server**: the address and token come only from the developer's own
  settings, never from a file in git, as today.
- **The hub's port** is open to the machine alone. The worker keeps each package's code apart, as in
  production.

## Risks / Trade-offs

- A tunnel can make a shared server look local. The protected check covers production; a shared,
  unprotected test server reached so is the developer's own doing.
- Each try leaves a version on the hub, and a server takes 20 publishes an hour by default. The guide
  says how to raise it on the developer's own hub.

Undoing it: revert the PR. No migration, no data change.
