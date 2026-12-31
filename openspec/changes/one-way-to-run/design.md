## Context

The owner agreed the design on 30-Dec-2026 (issue 271, points 1 to 6). The in-memory engine stays for
`fcon test`; `fcon run` was the only other thing that ran a flow outside a hub.

## Goals / Non-Goals

**Goals:** one way to run a flow; no secret of a flow on a developer's machine.

**Non-Goals:** `fcon test` and its engine; the ready-made integrations' own templates
(feather-tools/fcon-ready-made-integrations#23).

## Decisions

### 1. An address and a token come from the environment, else from `.env` in the current folder

As every other setting of the command line does (`fcon_cli/settings.py`). Only the folder the command
runs in is read, not the project's from below it: one rule for every command. `[environments]` in
`fcon.toml` is still refused, as a cloned project could send a developer's token to an address it chose.
A `.env` a cloned project carries has the same danger, so a token of the environment is refused for an
address of the file: both come from the file, or the address from the environment.

Rejected: keeping `fcon.local.toml` for environments only. A second file, for two values.

### 2. Every new project gets `.env.example`, a template's copy too

`fcon new` writes it, from one file. A template package can't carry one: its build leaves out `.env.*`,
so a maintainer's own never ships. A template that brings its own keeps it.

### 3. A template's `fcon.toml` keeps its example settings

`fcon check` checks them, and the guide's commands set the same values on the hub. Their addresses are
those the hub's worker sees from Docker: `host.docker.internal` for the simulator, `db` for the
checkout's Postgres.

### 4. What the checkout gives a trial

- `FCON_HUB_DATA` in the checkout's `.env` names a folder the hub's worker sees as `/data`, for DuckDB
  files. Without it, an empty volume.
- The simulator's compose file lets it answer as `host.docker.internal`.
- POS 1 takes two made-up refresh tokens. A hub refuses one token for both sides of a connection, and
  the two example templates read from and write to "pos".

## Threats

- **A token in git**: the skeleton and the templates ignore `.env`; the check warns.
- **A cloned project's address**: a developer's exported token never goes to an address of the project's
  files.
- **A folder shared with package code**: only on the developer's own hub, and a folder of its own: a
  project's folder holds the developer's token.

## Risks / Trade-offs

- A try takes about 11 seconds where `fcon run` took 1.3 (measured 30-Dec-2026): it builds, installs and
  starts the package as production does. `fcon test` still answers at once.
- A hand-started run of a flow fed by webhooks reads nothing, as in production. The webhook template's
  guide sends one.

Undoing it: revert the PR. No migration, no data change.
