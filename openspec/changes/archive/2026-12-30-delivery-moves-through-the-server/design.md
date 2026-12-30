## Context

Two paths move a delivery today. `fcon data retry|skip|supersede|resend` open the product's
database and call the ledger's functions as `system:fcon-data`. Build 2 of issue 209 added the
server's path: the dashboard and `POST /api/v1/deliveries/{id}/…` call `delivery.moves`, which
checks the caller's role, reads the row version and writes the audit record under the person or
token, then calls the same ledger functions. This change removes the first path.

```mermaid
flowchart LR
    page[Dashboard] --> moves
    cmd["fcon deliveries (token)"] --> api[API] --> moves
    moves["delivery.moves:<br/>role, row version, audit"] --> ledger["ledger: operating, resending"]
    old["fcon data retry|skip|supersede|resend<br/>(removed)"] -. direct .-> ledger
```

## Goals / Non-Goals

**Goals:** one path for retry, skip, supersede and send again; every scenario that drove the old
commands checks the same thing through the new path.

**Non-Goals:** `fcon data deliver` (build 3b); the other `fcon data` commands; any ledger move.

## Decisions

### 1. The scenarios move onto `fcon deliveries`, not the dashboard

The deliveries page object runs `fcon deliveries retry|skip|supersede|send-again` against the
scenario's own environment ("staging", already started for `fcon holds`) with an operator's token
of its own, made once. The scenarios' words stay: "the user" acts, and the page object chooses how.
Supersede now always needs a reason; the page object gives a fixed one where the words give none.

Rejected: the dashboard. Each move would need a signed-in browser in scenarios that otherwise run
no browser, which is slower, and the page's Skip and Supersede are already covered by build 2's own
scenarios.

### 2. The ledger's functions stay

`operating.retry|skip|supersede` and `resending.resend` stay: `delivery.moves` calls them. Only the
command-line wrappers in `fcon_cli.deliveries`, their arguments in `fcon_cli.main` and their tests go.

## Risks / Trade-offs

- A script that called the old commands breaks. Nothing is released yet (#266), and the
  replacement is named in the docs and in each command's help.

Undoing it: revert the PR; no data changes.
