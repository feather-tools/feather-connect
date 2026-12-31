# 0065. A flow runs only through a hub server

- Status: proposed (needs the owner's acceptance)
- Date: 2026-12-31
- Decision-makers: the project owner
- Decided in: issue #271 (agreed 30-Dec-2026; `openspec/changes/one-way-to-run`)
- Amends: 0027 (the local settings file), 0032 (where an address and a token are found)

## Context and Problem Statement

`fcon run` ran a flow in the command line's own process, on the in-memory engine, with settings and
secrets from `fcon.local.toml` and connectors signed in there. Approvals, budgets, tries, sign-in and
"the newest version wins" each had to work there too, or be missing, and each difference was a bug
waiting to be found. A flow's secrets lay in a file on the developer's machine.

## Considered Options

- **One way, through a hub.** A developer runs a hub of their own and tries a flow on it with
  `fcon dev`. `fcon run` and `fcon.local.toml` go.
- **Keep both**, sharing more of the code.

## Decision Outcome

Chosen option: "one way, through a hub". What a developer sees is what test and production do.

- The project commands that read only the project's files stay local: `fcon new`, `check`, `test` (on
  the in-memory engine) and `build`.
- `fcon dev` only chains the server's own steps, and only on an unprotected server on the same machine.
- A server's address and token come from `FCON_ENV_<NAME>_URL` and `FCON_ENV_<NAME>_TOKEN`: the
  environment, else the `.env` of the folder the command runs in. Nothing reads `fcon.local.toml`.
- A flow's settings and secrets are set on the hub, where they are sealed and audited.

### Consequences

- Good: a feature is built once, and a developer's trial finds what production would.
- Good: no flow's secret is kept on a developer's machine.
- Bad: a try needs Docker, and takes about 11 seconds where `fcon run` took 1.3. `fcon test` still
  answers at once.
- 0027's other parts (the project's files, the one form of answers) and 0032's (the API, its tokens,
  https) stand.
