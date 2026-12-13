# 0035. The scheduler's leader: a session lock, a term row that belongs to no tenant, and a scan of scheduled flows

- Status: accepted
- Date: 2026-12-08
- Decision-makers: the project owner (accepted 13-Dec-2026)
- Decided in: issue #44, design decisions 1, 2 and 4

## Context and Problem Statement

With several servers running, exactly one must schedule (R5.11, #42 point 5). A Postgres session
lock picks one, but a leader frozen past a dropped connection can wake and write after another
server took over. #42 round 3 asks for a term number in a leader row, checked in every decision.
Leadership is the product's, not a tenant's, while conventions 11 and 14 put a tenant on every
row; and the leader has to find every tenant's scheduled flows, a read across tenants that ADR
0030 does not list.

## Considered Options

- One leader row with no tenant, written only by the leader loop; the scan of scheduled flows
  added to ADR 0030's statements across tenants.
- A leader row per tenant, each with its own lock and term.
- The lock alone, with no term.

## Decision Outcome

Chosen option: "one leader row with no tenant", because there is one scheduler for the product,
and the term check is one indexed read in each decision's transaction.

- `fcon.scheduler_leader` holds one row: `term`, `server`, `since`, and the who-and-when columns.
  Only `fcon_server.engine.leader` writes it, in plain SQL with no audit record (the engine's own
  move, as ADR 0030); its log line records each term taken.
- `scheduled_flows` joins `claim` and the sweeper's scans as a statement the store runs across
  tenants; each row gives its tenant, and every write for it runs in that tenant's context.

### Consequences

- Good, because a stale leader's writes fail on the term, and a takeover needs no operator.
- Bad, because the row is a second exception to conventions 11 and 14: the code review checks that
  no other table goes without a tenant.
- Rejected: a row per tenant, which multiplies locks and terms for one decision-maker; the lock
  alone, which lets a frozen leader contradict the new one.
