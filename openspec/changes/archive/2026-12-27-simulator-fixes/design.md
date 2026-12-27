## Context

Issue 144 (rating green, M1.1) lists nine faults the Codex review of PR #142 found in the
simulator. The issue says how to fix most of them; the decisions below are the ones where a good
engineer could pick otherwise. Only `simulator/` changes (ADR 0040: the simulator is a uv project
of its own, apart from the product).

```mermaid
flowchart LR
    program["Connector or test program"] -- "reads, writes, postings" --> sys["ERP 1 / POS 1 routes"]
    test["Acceptance test"] --> control["Control API and page"]
    subgraph sim["fcon-simulator (one process)"]
        sys --> state[("SystemState<br/>entries, deletions, settings")]
        control --> state
        auto["Automatic mode<br/>(one timer per system)"] --> state
        state --> file[("State file<br/>(SQLite)")]
    end
    state -- "price added or changed" --> hub["Hub's webhook address<br/>(checked at start)"]
```

## Goals / Non-Goals

**Goals:** the nine fixes of issue 144, each with the inner test that shows it, and acceptance
scenarios for the five a connector or a tester can see.

**Non-Goals:** any product change; new failure scenarios; ERP 1 or POS 1 serving deletions.

## Decisions

### 1. Deleted entries are kept only by a system that serves them (item 8, owner's choice, 22-Dec-2026)

`SimulatedSystem` gets `serves_deletions: bool = False`. While it is off, `SystemState` keeps no
deleted entry, in memory or in the state file, and drops any an older state file holds when it
loads. While it is on, it keeps the newest `MAX_ENTRIES` (10,000) per kind and drops the oldest
past that. ERP 1 and POS 1 leave it off; the kit's own tests turn it on for their test system,
and `simulator/README.md` tells a plug-in's author to turn it on when the system's reads of
changes report deletions.

Rejected: only a cap for every system (memory and state-file rows for deletions nobody ever
reads); keeping none for every system (the kit's `deletions()` would answer nothing for a
plug-in that serves them).

### 2. A read of one entry follows the list's data faults, as POS 1 already does (item 5)

ERP 1's read of one entity takes the entry from what a list read serves (late rows, field added,
field removed), so an entry held back while late rows are on is not found (404, in ERP 1's OData
error), and a field added or removed shows on the one entity too. Duplicated entries do not
apply to one entity. POS 1's `one_invoice` already works this way; the shared step goes into the
kit (`SystemState.served_one(kind, key)`), and both systems use it.

Rejected: serving the entry as held while late rows are on (a connector that reads one entry
after a list would see an entry the list held back, which no real lagging replica does).

### 3. A POS expiry is "switched on" only when its setting goes from off to on (item 7)

`ExpirySwitch` stops comparing objects. The state counts, per scenario, the times it was switched
on: setting that one scenario on counts every time (a test may expire the tokens again with no
call between, as today); setting every scenario at once (the page's Save, or one share for all) counts only a scenario
that was off and is now on. The switch compares the count with the one it saw at the last call.

Rejected: comparing the setting's values with the last call's (a test that switches the expiry
on, off and on again between two calls would be missed); a listener hook in the kit (more kit
surface for one scenario).

### 4. A round of automatic mode leaves out the prices when no product is held (item 6)

A maker that cannot make an entry for want of another kind's entries raises `Refusal`, as
`make_price` does today; `_add` and `_change` in `automatic.py` catch it (a change also asks the
maker for its new values), make no new or changed entry of that kind this round, and the round
goes on to its deletes and to the other kinds. Nothing is logged for it: a round with
nothing to price is normal, and a line every round would fill the log.

Rejected: making a product first so a price can be made (automatic mode would add entries the mix
did not ask for); logging each skip.

### 5. A posting is one transaction of the state file (item 4)

`post` in `erp/postings.py` wraps the document and its items in `SystemState.changes()` (today's
private `_changes()`, made public in the kit), so the state file commits the header and every
item together; the writes inside it nest in that transaction.

Rejected: writing the items first and the header last (a stop still leaves orphan items).

## Risks / Trade-offs

- A state file written before this change keeps deletions rows for ERP 1 and POS 1; they are
  dropped when it loads (decision 1), so a downgrade still runs on it.
- Undoing the change is reverting it: no schema or data change that a previous version cannot
  read.
