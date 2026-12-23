## Context

Issue 42 point 7 agreed how call budgets work (owner, 28-Nov-2026), amended by review round 1
fix 5 (blocks carry their windows and expire with the shortest), round 1 level 2 (budget waits
are task waits; a budget's waiters are woken together), round 2 level 2 (a low-priority block
has a short lifetime) and round 3 (a wait mid-delivery moves the delivery back to waiting; a read
waiting mid-way keeps its read lock; the budget service alone touches budget waits). Issue 46
builds it. The ten choices #42 leaves open were agreed by the user on 21-Dec-2026 (issue 46's
design choices); each is a decision below, for the owner to confirm on the PR.

What exists: the shared web client (`fcon_sdk.boundary.web`) adds each call's declared `cost` to
a count the host reports with every block; the supervisor only logs it. A dataset may name a
`budget`, recorded in the catalog and used by nothing. The engine has the waiting state with the
reason `budget`, and `wait()` that parks a claimed task without spending a try. The host and the
supervisor already talk mid-block for lookups (`lookup` frames).

```mermaid
flowchart LR
    subgraph host["package host"]
        conn["connector code"] --> web["shared web client<br/>calls left in the block"]
    end
    web -- "calls frame: want n" --> sup
    sup["supervisor<br/>holds the task's block"] -- "granted n for s seconds,<br/>or wait until T, or never" --> web
    sup <-- "take / give back<br/>one short transaction" --> svc["budget service<br/>fcon_server.budgets"]
    svc <--> rows[("fcon.budget<br/>fcon.budget_window")]
    svc -- "park: waiting for budget X until T" --> task[("fcon.task")]
    leader["scheduler leader's tick"] -- "wake due waiters" --> svc
    ops["fcon budgets set"] -- "limits; wakes waiters" --> svc
```

## Goals / Non-Goals

**Goals:** budgets named on datasets and routes; operator limits per window and a reserved share;
blocks taken against every window at once; the host asking for calls mid-block; waits for reads,
deliveries and event fetches that resume where they stopped; waking waiters together; the
one-call check of R6.12; the `call-priority` setting; `fcon budgets`.

**Non-Goals:** the budgets page (R7.7) and budget use on the overview (R7.1), M1.1; changing a
budget for a while (R8.7); a record's cost and previews (R13.2's second half, R8.8); the
`fcon check` budget warning (R1.5); ordering claims by priority (point 8, not asked by #46);
connection tests and self-checks (not a flow's work: counted nothing, limited by nothing).

## Decisions

### 1. A budget is a name the code gives, on a dataset or a route

A dataset's `budget` (exists) covers its reads and its event fetches; a new `Route(budget=)`
covers its deliveries and reversals. The catalog records both. A task's budget is read from its
entry's definition when it is claimed, as its connection is. No budget named: the host counts
calls as today and never asks for any.

Rejected: a budget per connection made automatically (two connections to one system could not
share a limit, and one connection could not be split between budgets).

### 2. Limits are an operator's, per environment, in their own table

`fcon.budget` holds one row per tenant and budget name that an operator has set: calls per
second, minute, hour and day (each optional) and the reserved share (whole percent, 0 to 90,
default 0). Written through the store's helpers, so each change is audited with its reason; a
protected environment refuses a change without one, as settings do. `fcon budgets set <name>
[--per-second N] [--per-minute N] [--per-hour N] [--per-day N] [--reserved P] [--reason ...]`,
`fcon budgets clear <name>`, `fcon budgets` (each budget the code names or the operator set,
its limits and each window's calls used now), through the API like other server commands, at
the operator role. Setting or clearing limits wakes the budget's waiters in the same
transaction. A set whose reserve, with the limits kept, leaves no call for normal priority in a
window ("1 a second with 10% reserved leaves no calls for normal-priority work") is refused, as
a wrong value is (review round 1): every normal-priority call would else never fit. A budget
with no row limits nothing but is still counted (decision 3).

Rejected: limits in the code's definitions (#42 makes them operator settings); per-entry
settings (a budget is shared by many entries, so it would have many values); a default limit
taken from a connector package's declared calls (a guess no operator made).

### 3. Windows: fixed, in UTC, one row per budget and window

`fcon.budget_window`: tenant, budget name, length (`second`, `minute`, `hour`, `day`), the
window's start and the calls used in it. A window's start is `date_bin(length,
statement_timestamp(), epoch)` (ADR 0029): the database's clock, UTC, aligned to the epoch. A row
whose start is behind the current one is reset (used 0, the new start) by the next take. The
time is read once the rows are locked, in the next statement, and a start is never moved back,
so a take that waited for the rows across a window's end counts in the window it got them in
(review round 1). Every
budget counts its day window whether or not it has a limit, so `fcon budgets` shows the calls
used today; the other windows are counted only while limited, but each has its row from the
budget's first take, so the rows a take holds never grow mid-take. A take holds them before it
reads the limits, so one that waited behind an operator's change counts against the new limits
(review, Codex round 1). Rows are written by the budget service
alone, without an audit record (ADR 0048). Rows are locked in the order tenant, budget, length,
so two takes never deadlock; a give-back and a park lock all of the budget's rows, in that order,
before anything else.

Rejected: rolling windows (a row per call, which #42 rejected as a hot table); a day in a chosen
time zone (another setting; noted for the owner, since some systems reset their daily limit at
their own midnight).

### 4. Priority: a `call-priority` setting, high or normal

One line each in the flow's and the route's settings: `call-priority`, `high` or `normal`, default
`normal`, given in the code's definitions or by an operator. A route with no value of its own
takes its flow's. A read or seal task takes its flow's priority; a deliver task its route's. High
may take a window's whole limit; normal only the limit minus the reserved share (rounded up: 10
calls with 30% reserved leaves 7). The engine's `low` priority (backfills, later) counts as
normal.

Named `call-priority`, apart from the route's `priority` in code, which orders its work (the
owner, 23-Dec-2026).

Rejected: priority in code only (#31 point 2 makes it an operator setting too); a third budget
level for `low` (#42 names two).

### 5. Blocks: small, short-lived, given back to their own window

A block is the calls granted to one task at a time: `min(50, wanted)` raised to the asking
call's cost, and at most a tenth of the smallest limited window's limit (at least one call). It
is granted when every window has room for the whole block at the task's priority, or, when a
window has room only for less, what is left as long as it pays for the asking call (adversarial
round 1: else a batch that fits its window could never make its last call); it adds to each
window's used count in the same statement. A block carries each window's start (its id)
and ends at the end of the shortest window it was checked against, or 10 seconds after it was
taken if that comes first, at any priority (rounds 2 and 3; adversarial round 2: else a block
taken before a limit was set or lowered goes on spending past it, for up to a day). The supervisor keeps the
block; when the task ends, waits or asks again, the unused calls are given back, subtracted only
from windows whose start is still the block's. A worker that dies holding a block wastes its
unused calls until the window ends: slight under-use, never over-use.

Rejected: one update per call (one hot row); a share per worker (wrong with uneven work, no
shared reserve); blocks without a lifetime (an idle block of normal work would hold the reserve).

### 6. The host asks; the supervisor takes; the call waits or fails inside the connector

The read, deliver and event frames name the task's budget. The web client keeps the calls left
in its block; a call that costs more than it has left sends `calls` (`want`) and waits for the
answer, as a lookup does, one ask at a time when a connector calls from several threads: `granted` with the calls and the seconds they last (the host drops
them after that, by its own steady clock, less a margin), `wait` with the budget and the time,
or `never` with the reason. A wait or a never is raised in the connector's call as an error its
own code can't catch (a `BaseException`, as `ProtocolError` is), and the host ends the task with
`waiting` or a lasting failure. The supervisor then parks the task (decision 8): a read keeps its
version, cursor and read lock, and the next claim resumes from the cursor; a deliver task's
delivery moves applying to waiting with it (round 3's pairs), and the block is sent again, its
idempotency keys making that harmless (R6.3); an event seal hands its claimed events back,
untried, as for a rejected token. Calls reported with a block are what the block was spent on;
the rest is given back.

Rejected: an allowance handed out with each block or frame (a block that needs more calls could
never finish; the host would still have to ask); the supervisor counting calls after the fact
(the limit would be passed before anyone knew).

### 7. Only work that could never finish fails at once (R6.12)

A single call whose cost is over the smallest limited window's limit at its priority is answered
`never`, and fails the read, delivery or fetch at once, lasting, naming the budget: no window
could ever pay for it. Anything else that needs more calls than a window allows waits for the
next window and carries on where it stopped (the owner, 23-Dec-2026, changing R6.12): a read
from its cursor, and a delivery or an event seal in batches cut to fit the window (decision 9).

Rejected: a read's estimate of its calls, failed when over the longest window (R6.12 as first
written; the owner, 23-Dec-2026): a read resumes across windows, so it fails reads that would
finish.

### 8. Waits and wakes are the budget service's

A task that can't get its block is parked by the budget service: `wait(..., "budget")` with its
"not before" set to the earliest end among the full windows, and a new column,
`task.waits_for_budget`, naming the budget. The park locks the budget's window rows first and
looks again: calls given back between the take's answer and the park woke nobody, so a task
whose block fits at its priority by now is queued at once instead. A read or seal asked to
cancel ends cancelled at the park, its read cleaned up, as at a block boundary; a deliver task,
whose worker never reads the cancel flag, waits (review round 1). The service wakes all of a
budget's waiters at once, in one statement: when calls are given back and every limited window
then has room for a call at normal priority (calls given back into the reserve alone wake
nobody; high-priority waiters then wake when their window ends), when an operator changes the
budget's limits, and from the scheduler leader's tick for waits whose "not before" has passed
(every 5 seconds; a budget whose wake fails is logged and left to the next tick). The claim's
fairness and priority then apply as for any queued task. Waking clears `waits_for_budget`; the
column carries no check tying it to the waiting reason, so the previous release still wakes and
parks tasks during a rolling deploy (convention 15). The run's page and `fcon runs` print "waiting for budget shop-api until
14:05" from those two columns.

Rejected: each waiter checking every second (#42 round 1 level 2); waking in the sweeper (round
3 gives budget waits to the budget service alone).

### 9. A batch bigger than a window is cut to fit

A delivery replays its unfinished block after a wait, and an event seal fetches all its claimed
events again, so a batch needing more calls than a window allows would spend every window on the
same work and never finish (Codex review round 1). The owner chose to cut such batches
(23-Dec-2026, option B): `budgets.batch_limit` gives the fewest calls any limited window of the
task's budget allows at its priority, after the reserved share. A delivery's first start
(`order.start`) fixes its block size at `min(batch-size, that)`, one call a change, and its later
starts keep it, since a block's number is part of its changes' idempotency keys; blocks done are
never sent again, so the delivery finishes window by window, in order. A seal claims at most that
many fetch batches' events (`claim_events`'s `most`), and the slice's next seal takes the rest.
The task's log says "split to fit budget shop-api: 1,000 calls per hour; 5 blocks" and, for a
budgeted delivery, "block 2 of 5 sent". A batch that fits is unchanged. Planning only: no ledger
change. A delivery whose blocks were fixed before a limit was set or lowered keeps them (owner
follow-up, M1.1).

Rejected: failing such a batch as never fitting (the owner chose to split); keeping the outcomes
already sent across a wait (a ledger change).

### 10. Nothing waits or replays for ever (convention 19)

The owner's rule (23-Dec-2026): work that can't make progress is stopped with a lasting failure or
a visible state that says what is wrong and what to do. Every wait, wake and resume of a budget,
and its bound:

| Case | Bound |
|---|---|
| A task waiting for its budget | Visible: "waiting for budget shop-api until 14:05" on the run's page and in `fcon runs`. Woken by calls given back that leave room at normal priority, by a limit's change, and by the leader's tick once its window ends (every 5 s; with no `fcon server`, nothing wakes it, as nothing schedules: the runbook's entry) |
| A wait of 2 s or less (a second's window) | Waited in place by the supervisor, up to 3 times, then parked as above; nothing is replayed |
| Work replaying the same calls after each wait (a block larger than a window, a page needing more than a window, a listing or a seal that starts over, a reverse) | The supervisor counts the calls spent since the last progress a wait keeps (a read's block written, a delivery's block done); when they and the next call are more than the longest limited window it would be parked for allows, and were all spent in that window's current one (adversarial rounds 4 and 5: calls between two cursors may span many shorter windows; replays within a shorter window are caught by the waits without progress, below), it answers never: the work fails lasting, "never fits budget shop-api (1,000 calls per hour): raise the limit or retry". A retry after the limit is raised carries on |
| A delivery failing between budget waits | A budget wait keeps the delivery's tries, so its tries run out as usual (round 1, finding 7; this changes 46.md's choice 8: the owner, 23-Dec-2026, under convention 19) |
| One call over every window | Fails at its first try (decision 7) |
| Grants arriving too late to use | The host waits each out until its window ends, at most 3 times, then fails the call: "this worker reaches its supervisor too slowly" |
| A read cancelled while it waits | Its read is cleaned up by the slice's next read, even while its run is open (a day's run) |
| Work that keeps losing its turn (other work takes each window's calls first, or its first step needs more than is left each time) | The task counts its parks in a row with no progress since it was claimed, once a window (`fcon.task.budget_waits_without_progress`, kept across claims; a park until the same end as the last is the same wait, woken early by calls given back, and the supervisor does not stop it then: adversarial rounds 3 and 4; a read's claim ending at a cursor this read was at before, in this claim or an earlier one (`fcon.task.budget_cursors_seen`, keys of the cursors each parked claim was at), made no progress: a cursor alternating across claims reaches the bound (the owner, 23-Dec-2026, R5-1)); an operator's retry counts afresh; after 3, the next wait is answered never: "made no progress through budget shop-api in 3 waits: …; raise the limit, give this work a reserved share, or retry" (adversarial round 2). Until then it is visible as waiting with the time |
| A block taken before a limit was set or lowered | Every block ends within 10 seconds, high priority too, so a new limit binds within 10 s (adversarial round 2) |

## Threats

Budgets touch work across workers and outside input (the host's asks); `security-baseline`.

**Budgets limit calls for a buggy package; they are not a wall against a hostile one** (the owner,
23-Dec-2026). Package code runs in the host's process, so a hostile package can open its own
sockets, or reach into the web client's private parts (adversarial round 3, L1-1), and no budget
can stop it. That protection comes from host isolation (ADR 0046) and the egress rules. What a
budget guards against is a correct or careless package passing the other system's limits: every
call through the shared web client is paid for, redirects included, and a client is closed when
its task ends.

- **A package host asking for calls it shouldn't** (a buggy or hostile package): the supervisor
  takes blocks only for the claimed task's own budget, read from the catalog, never from the
  frame; `want` is capped at 50 and checked as a whole number; asks outside a budgeted task are a
  protocol error. A host can at most use its own task's budget, which is what a budget is for.
- **A host spending calls after its block ended**: the host drops expired calls by its steady
  clock; a host that keeps calling anyway is package code bypassing the shared web client, which
  no budget can stop (noted; the isolation of hosts is #66).
- **One tenant using another's budget**: every row carries the tenant from the claim
  (convention 11); a budget name is scoped to its tenant.
- **Starving one budget's work by another's** (R6.13): a waiting task holds no worker slot and no
  claim count (the wait clears it), and budgets are independent rows.
- **A budget name in a log line**: names are not secret; addresses, tokens and bodies are never
  logged.

## Risks / Trade-offs

- [Hot rows] → One take per block of up to 50 calls; a per-second limit of 10 makes blocks of one
  call, which costs speed only (#42 round 2 level 3).
- [The leader's 5-second tick] → A per-second wait can last up to 5 seconds longer than its
  window. Wakes on give-back usually come sooner.
- [Calls counted by declared cost] → A connector that understates its cost passes the real limit;
  the other side's 429 still follows point 4.

## Migration Plan

One expand-only migration: `fcon.budget` and `fcon.budget_window`, the optional
`fcon.task.waits_for_budget` and `fcon.task.budget_waited_until`, and
`fcon.task.budget_waits_without_progress` and `fcon.task.budget_cursors_seen`, with defaults
(convention 15). The previous release ignores all six. Undo: clear
every budget's limits (`fcon budgets clear`), which limits nothing again; the rows stay.
