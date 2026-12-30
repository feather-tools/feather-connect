## Context

Workers deliver: a deliver task per delivery, claimed by a worker that hosts its package version,
tried again after a passing error with waits that double from a minute. `fcon data deliver` was a
second sender, in its own process, on the project's folder. About 107 acceptance scenarios in 11
specs delivered with it, synchronously: "the user delivers to the warehouse" sent every delivery
that could start, then returned. `fcon data replay`, `reverse`, `dismiss` and `xref --set` moved the
ledger in the database as `system:fcon-data`; build 2 (#269) put retry, skip, supersede, send again
and dismiss in the API and `fcon deliveries`.

```mermaid
flowchart LR
    step["acceptance step:<br/>the user delivers"] -->|time passes| task[(deliver tasks)]
    step -->|starts, waits, stops| worker[fcon worker --package project]
    worker -->|claims| task
    worker --> host[package host] --> warehouse[test warehouse]
    cmd["fcon deliveries replay|reverse|xref (token)"] --> api[API] --> moves["delivery.moves:<br/>right, row version, reason, audit"] --> ledger[(ledger)]
    old["fcon data deliver|replay|reverse|dismiss|xref<br/>(removed)"] -. direct .-> ledger
```

## Goals / Non-Goals

**Goals:** one sender; every change to the ledger through the server; each moved scenario checks
what it checked; each acceptance shard under 30 minutes.

**Non-Goals:** `fcon run` and `fcon.local.toml` (#271); moving the other local commands that change
data (listed in ADR 0064); a dashboard button for replay, reverse or correcting an id.

## Decisions

### 1. A delivery step starts a worker, lets it work what is due, and stops it

`DeliveryCommands.deliver` starts `fcon worker --package <project folder>` on the scenario's
database, waits until no deliver task is claimed or due, and stops the worker. The scenario's words
stay ("the user delivers to the warehouse"); every route of the project is delivered, as a worker
does.

Rejected: one worker for the whole scenario. It would deliver as soon as a read made a delivery,
before the step that says so, and the scenarios that check what waits before delivering would see
it sent.

### 2. A delivery step is time passing

Before the worker starts, the step brings every queued deliver task's next try forward to now: what
waited for its next try, or behind an earlier delivery, may go. While it runs, the step also waits
for a task whose delivery is still waiting and whose next try comes within three retry waits (one
behind an earlier delivery of its slice that is being sent). A delivery tried again after a passing
error is left for the next step, as `fcon data deliver` left it applying; one behind a failed or held
delivery waits for a person; one of a paused route for the pause's end.

Rejected: a retry wait so short that the worker tries again within the step. A scenario that looks
at a delivery between its tries ("skipped between its tries", #209 build 2) would see it sent.

### 3. The retry wait is a worker setting

`FCON_WORKER_RETRY_WAIT`, whole seconds, sets the first wait before a passing error is tried again;
the later ones double from it up to the longest wait (15 minutes), and a task still gets 6 tries.
Default a minute, as today. The acceptance suite sets 5 seconds, so a delivery behind an earlier one
of its slice goes within the step. It is an operator's setting like `FCON_WORKER_TASKS`, documented
in `docs/deploy.md`, not a path only tests use.

Rejected: a test hook that skips the waits. The owner wants no code path that only tests take.

### 4. A killed worker replaces a killed `fcon data deliver`

Both scenarios stay, each re-aimed. In each the warehouse ends the worker's package host part-way,
the step kills the worker before it tries again, and the next delivery step's worker finishes the
delivery without posting anything twice. "A delivery killed part-way" becomes "A worker killed before
the hub recorded what the warehouse took": the host ends after the warehouse wrote the first block,
before its answer reached the hub. Crash-recovery's killed worker holds the write before it takes
effect, so it does not cover this window (Codex, round 1). "New code installed mid-delivery" becomes
"A delivery a killed worker left part-way goes on from where it stopped": the host ends before the
second block, after the hub recorded the first. Its "new code installed" step goes: a task keeps the
version it names, so new code takes over only through a switch, which package-switch covers.

### 5. Replay, reverse and a record's id at the destination join `fcon deliveries`

Each follows build 2's moves: the right (`ACT_ON_DELIVERIES`, an operator's), a reason always,
the row version read, the audit record under the caller. `POST /api/v1/deliveries/{id}/replay` and
`/reverse`; `GET` and `POST /api/v1/routes/{route}/cross-references/{key}`. `fcon deliveries xref`
shows the id and, with `--set` and `--reason`, corrects it, so `fcon data xref` goes whole.

Rejected: keep `fcon data xref` for showing only. Two commands for one thing, one reading the
database directly.

### 6. Convention 22 is checked by a test

A test of fcon-cli reads each command module's imports and fails when one not on its list imports
the store (`fcon_cli.services.open_store`). The list names each allowed module as an exception
(convention 22) or as still to move (ADR 0064).

Rejected: an import-linter contract. A new dependency for one rule; the list with its reasons reads
better as a test.

## Threats

- **New routes that change data** (replay, reverse, correcting an id): the token's role is checked
  before the body is read; each acts only at the row version read (409 otherwise); a reason is always
  needed and a refusal without one is audited; the audit record names the token's user.
- **A route and key in the address**: the route's name is checked as plain text of at most 300
  characters, as build 2's routes do; the key is looked up as given, never interpolated into SQL.
- **The acceptance worker**: runs on the scenario's own throwaway database, with the run's own keys.

## Risks / Trade-offs

- Acceptance runs get longer: a worker starts at each delivery step. The PR records the merge queue's
  shard times before and after; past 30 minutes, the shards are raised.
- A developer can no longer send a delivery without a worker: they start one on their project.

Undoing it: revert the PR; no data changes, no migration.
