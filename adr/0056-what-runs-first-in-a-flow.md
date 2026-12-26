# 0056. A flow's waiting work is claimed by what started it, with room kept for urgent work and turns for the rest

- Status: accepted (the owner, 26-Dec-2026)
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #164, design point 5; built in issue #205

## Context and Problem Statement

The engine claims each flow's oldest waiting task first (ADR 0028, ADR 0030's one claim across
tenants). A dataset will soon be polled, pushed to, compared in full and synced by hand at once. A
comparison can queue many long reads, and a webhook's record would then wait behind all of them. The
owner decided the order: a manual sync or force push, webhooks, the scheduled poll, the full
comparison; nothing running is stopped; one place and a share of the source's call budget are kept for
the first two; and the others still get their turn (convention 19).

## Considered Options

- Each task carries its *trigger*, what started it, and the one claim statement orders by it.
- The existing `priority` column (high, normal, low) given by trigger.
- A queue, or a pool of workers, per trigger.

## Decision Outcome

Chosen option: "each task carries its trigger". `manual` and `event` are *urgent*; `poll` and
`comparison` are *scheduled*. In short:

1. **Order.** Within a flow and a priority, the claim takes tasks by trigger, then age. Between flows
   nothing changes: high priority first, then each flow's first task, then each flow's second.
2. **A turn for each.** Once a minute, for each trigger of a flow, the first included, the task that has
   waited longest goes ahead of the order if it has waited a minute and no task of its trigger was
   claimed in that minute. Of two such turns, the trigger claimed longest ago goes first: tasks longer
   than a minute leave both due at every claim, and a fixed order would keep the last one waiting; and
   the first trigger takes its turn too, or long comparisons, due at every claim, would keep it waiting. The
   claim's time is kept on the task (`last_claimed_at`).
3. **A place kept.** Scheduled work takes at most all but one of a flow's places, and all but one of a
   worker's tasks at once. A flow or a worker with one place keeps none: the order and the turns do it.
4. **A share of the calls kept.** In a budget named by a dataset whose source can fetch by key,
   neither urgent nor scheduled work may use the last tenth of a window by itself: at 100 calls a day,
   comparisons and polls stop at 90, and so do webhooks. The window row counts the urgent calls apart.
5. **A delivery** has the trigger of the read that made its version. Deliveries of a route's slice go in
   order, so an urgent one lends its trigger to those waiting in front of it.

### Consequences

- Good, because the order is in one statement, seen and tested in one place, and holds for every worker.
- Good, because each promise works in both directions: urgent work can't be blocked, nor block for ever.
- Bad, because a worker with 4 tasks at once runs at most 3 scheduled ones, also when nothing urgent comes.
- Bad, because a tenth of such a budget is out of reach for a source that is only ever polled.
- Rejected: the `priority` column, as it ranks flows against each other, so every flow's webhook would
  go before every other flow's poll, and the fairness between flows would be gone. A queue or a pool per
  trigger, as idle places could not be lent, and there would be four orders to keep fair.

This adds to ADR 0028 and ADR 0030 and replaces neither.
