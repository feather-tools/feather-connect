## Context

The durability run (#47) already starts a hub of its own in a script and runs weekly. This one reuses its hub and its
shop, and measures instead of breaking things. The owner approved the plan, with these choices, on 1-Jan-2027.

```mermaid
flowchart LR
    wf["Load tests, weekly or by hand"] --> run["load_run.py"]
    run -->|a fresh one per measurement| hub["load_hub.py:<br/>server, worker, Postgres"]
    shop["outside_systems.py:<br/>shop and warehouse"] <-->|webhook only| hub
    run --> report["load_report.py"]
    old[("the last runs' reports,<br/>on their workflow runs")] --> report
    report --> verdict["PASS or FAIL"]
```

## Goals / Non-Goals

**Goals:** a number that can be compared from week to week; a failure only when something is really slower.

**Non-Goals:** a speed check on pull requests; a faster hub; a sizing guide (M2).

## Decisions

### 1. What is too slow

A number that misses its target, or is more than 20% worse than the middle of the last 4 runs. A slow run joins the
comparison, so an accepted slowdown stops failing after about three runs, with nothing to edit. Rejected: a baseline kept
in the repository, which someone has to raise and lower by hand; only the target, which hides a slow
slide from a number far above it.

### 2. GitHub's free runner, and only the same processor is compared

The free runner has a fixed number of processors and memory, not a fixed processor. The report names the processor, and
only runs on the same one are compared; until there are 3, only the target counts. Rejected: a larger runner, which
costs money on a public repository too.

### 3. A known miss is named, and does not fail the run

A run that fails every week is soon ignored. So a target the product is known to miss carries its issue, and the report
says it first. Getting 20% worse than usual still fails it. Rejected: leaving the number out until its issue is fixed, which loses the "before".

### 4. Each measurement has a hub of its own

A second million records in one database loads slower than the first, as the tables have grown. A fresh, empty hub
each time makes the three loads alike. For the webhook, the day and the approvals the run asks Postgres to count its tables once the
first records are in, as it does by itself on a hub that has run for some minutes; for the first load it does not,
since that is the case #282 broke.

### 5. The smallest setup is two containers of a fixed size

The server and the worker run from the checkout inside one container with 2 processors and 4 GB, and Postgres in another
of the same size. Rejected: the product's own image, which takes a build on each run to measure the same code.

### 6. The reports are kept on their workflow runs, for 90 days

That is some 12 weekly runs, and needs no right to write to the repository. A release's report goes on its pull
request. Rejected: a branch of reports, which needs a workflow that may push.

## Risks / Trade-offs

- A shared machine is now and then slow for reasons of its own. The guide says to run it again first.
- The bulk loads answer at once, so they measure the hub alone, not a real source or destination.
