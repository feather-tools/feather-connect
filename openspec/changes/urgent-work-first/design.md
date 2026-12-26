## Context

The owner agreed the order on 25-Dec-2026 (issue 164, point 5), and that the Postgres connector gains a
fetch by key. ADR 0056 holds the order's rules; here is what else could have been built another way.

```mermaid
flowchart LR
  hook["webhook, event"] -->|event| tasks[("a flow's waiting tasks")]
  hand["manual sync, force push (#208)"] -->|manual| tasks
  poll["scheduled poll"] -->|poll| tasks
  full["full comparison"] -->|comparison| tasks
  tasks --> claim["the one claim:<br/>trigger, then age; turns; places kept"]
  claim --> worker["a worker's tasks at once"]
  worker -->|"calls, by trigger"| budget[("budget window:<br/>all calls, urgent calls")]
```

## Goals / Non-Goals

**Goals:** urgent work passes scheduled work of its flow, and neither can shut the other out: in the
queue, on a worker, or in the source's calls.

**Non-Goals:** manual sync and force push (#208); an event beside a comparison of the same slice (#206);
the order between flows, and the `call-priority` setting, which stay as they are.

## Decisions

### 1. The share kept works both ways, and is counted apart

A budget window counts all its calls together. Keeping the last tenth for urgent work on that count alone
would protect webhooks, and leave polls to starve under a steady stream of them: they would wait three
windows and fail. So the window also counts the urgent calls, and each kind stops at nine tenths of its own.

| 100 calls a day | Urgent used | Scheduled used | Urgent may take | Scheduled may take |
|---|---|---|---|---|
| A long comparison | 0 | 90 | 10 | 0 |
| A flood of webhooks | 90 | 0 | 0 | 10 |
| Both | 60 | 40 | 0 | 0 |

The share is rounded down, and never takes a window's last call: a limit under 10 keeps none. The operator's
reserved share for high-priority work comes off first, as today. *Rejected:* taking urgent calls at high
priority, as the reserve is 0 unless an operator sets it, and is there for the flows they chose.

### 2. Only where urgent work can come

The share is kept in a budget that a dataset in the code names, whose source has `fetch`. A budget used only
by routes, or by sources that can't fetch, keeps its whole limit. *Rejected:* every budget, which would take a
tenth from systems no urgent read can reach.

### 3. Fetch gives the rows a poll would give

`fetch` reads through the same table or query, on the read side, with the values converted the same way, so a
record fetched unchanged has the fingerprint its poll gave it. The keys are one parameter, cast to the key
column's type so its index is used, `block_size` keys a query, all in one read-only snapshot.

- A key with no row is `Deleted`. So is one the column can't hold, such as `abc` for a number.
- Any error fails the whole fetch: an error never reads as "not there" (convention 21).
- A key that finds a row spelled otherwise (`01001` finds 1001) gives that row and no delete. The hub leaves
  the row out and sets the key aside, so a person sees it.

## Risks / Trade-offs

- [One scheduled task fewer per worker] → `FCON_WORKER_TASKS` raises it; said in the deployment guide.
- [The claim gets slower with a long queue] → the turn's look-up has an index and runs once per flow and
  trigger; the ranking already read every waiting task.
- [An upgrade with an old worker still running] → it claims oldest first and counts no urgent calls, until it
  stops. Nothing is lost: only the order is the old one.

## Threats (security-baseline)

The keys come from events, so from outside: they are bound as a parameter, never written into the SQL, and
table and column names are quoted as before. A refused value is masked in the reason and the log. No new right.

## Migration Plan

One migration, adding only: `trigger` (default `poll`) and `last_claimed_at` on `fcon.task`, an index for the
turn, `used_urgent` (default 0) on `fcon.budget_window`. **Undoing it:** put the previous version back; it
ignores them.
