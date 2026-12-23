# 0048. Call budgets: window rows counted in place, without an audit record

- Status: accepted (the owner, 23-Dec-2026)
- Date: 2026-12-21
- Decision-makers: the project owner
- Decided in: issue #42, point 7 (with round 1 fix 5 and round 3's budget service); built in issue #46

## Context and Problem Statement

Point 7 keeps each budget's use in Postgres, a row per window, updated each time a worker takes
or gives back a block of calls, so the limit holds across every worker and server (R6.5,
HC-07). Convention 14 writes rows through the store's helpers, which write an audit record for
each change. A busy budget takes a block every few seconds per worker; an audit record each
time would double the writes of a hot row for no reader, and the counts are not anyone's
decision to audit.

## Considered Options

- Window rows updated in place by the budget service alone, stamped (convention 12), with no
  audit record; the operator's limits kept apart and audited as usual.
- Window rows written through the store's helpers, each take and give-back audited.
- A row per call or per block, summed to check the limit.

## Decision Outcome

Chosen option: "updated in place, without an audit record", because a window's count is a
running tally the service owns, like the engine's own moves (ADR 0030), and what an operator
decides (the limits, the reserved share) stays audited in its own table.

- `fcon.budget_window` is written only by `fcon_server.budgets`, in short transactions of its
  own, locked in the order tenant, budget, window length.
- `fcon.budget` (the limits) is written through the store's helpers, with its audit record and
  the change's reason.

### Consequences

- Good, because a block costs one statement per window, however many workers share the budget.
- Good, because who changed a limit, and why, is in the audit log like any setting.
- Bad, because convention 14 gains another exception: the code review checks that only the
  budget service writes window rows.
- Rejected: auditing each take (doubles a hot row's writes for no reader); a row per call or
  block (a growing hot table to sum, which #42 point 7 rejected).
