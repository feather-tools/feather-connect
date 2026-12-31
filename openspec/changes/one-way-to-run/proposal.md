## Why

A flow can still run with no server: `fcon run <flow>`, in the command line's own process, with secrets
from `fcon.local.toml` and connectors signed in on the developer's machine. Every feature then has to
work in two places, or be missing from one. The owner decided on 30-Dec-2026 (issue 271, build 3c of
#209) that there is one way to run a flow, through a hub server. The change `dev-loop`, in the same
pull request, gave a developer the short way to do that.

What people get: what a developer sees when they try a flow is what production does, and secrets stay
on the hub, sealed and audited.

## What Changes

- **BREAKING:** `fcon run` is removed. `fcon dev <flow>` tries a flow on the developer's own hub.
- **BREAKING:** `fcon.local.toml` is removed. A server's address and token come from
  `FCON_ENV_<NAME>_URL` and `FCON_ENV_<NAME>_TOKEN`: the environment, else the `.env` of the folder the
  command runs in, which git ignores. A flow's settings and secrets are set on the hub.
- A new project, and one started from a template, has a `.env.example` and ignores `.env`. `fcon check`
  warns when a project's `.env` is not ignored.
- The five templates' guides take a developer through their own hub.
- The checkout's hub can be given a folder of the machine, for DuckDB files; the simulator answers a
  hub in Docker, and its POS 1 takes a second refresh token, as a hub wants one for each side.

`fcon new`, `check`, `test` and `build` still read only the project's files, and `fcon test` still runs
flows on the in-memory engine.

How we will know it is broken: nothing new runs in production. A command that names a server and has no
address says which variable to set.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `project-commands`: no local run and no local settings file; the developer's token stays out of git.
- `oauth2-sign-in`: no sign-in in a local run.
- `dev-loop`: the hub's address and token from the project's `.env`.
