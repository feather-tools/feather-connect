## Why

A developer can run a flow two ways today: on a hub server, or with `fcon run`, in memory, with no
server. Every feature then has to work in two places, or be missing from one. The owner decided on
30-Dec-2026 (issue 271, build 3c of #209) that there is one way to run a flow, through a hub server,
as in test and production.

Before `fcon run` can go, a developer needs a short way to run a flow on a server. Today that is
five steps by hand (build, publish, install, switch, Run now on the dashboard), a new version number
for each try, and a server and a worker nobody has set up on their machine.

What people get: one command, `fcon dev <flow>`, that puts the project on their own hub, runs the flow
and shows what each destination received; and a hub that starts with one Docker command.

## What Changes

- `fcon dev <flow>` checks and builds the project, publishes, installs and switches it on, starts a
  run of the flow, waits for it, and reports as `fcon run` does. The project's own version stays as it
  is: each try gets a version of its own, stamped with the time.
- It works only with a server on the same machine, and never with a protected one.
- The API starts a run, through the same service as the dashboard's Run now, and shows one run with
  its counts and each route's deliveries, set-aside records and holds.
- The checkout's `compose.yaml` gains an optional hub: a server and a worker, for development only.

Not in this change: removing `fcon run` and `fcon.local.toml`, with the templates, docs and scenarios
that use them. That is the second pull request of issue 271.

How we will know it is broken: every step the command takes is already logged and audited by the
server (publish, install, switch, run), under the token's user. No new alert.

## Capabilities

### New Capabilities

- `dev-loop`: a developer tries a flow on a hub of their own, in one step.

### Modified Capabilities

None.
