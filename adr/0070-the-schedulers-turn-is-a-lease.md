# 0070. The scheduler's turn is a lease in its leader row, not a session lock

- Status: accepted (the owner, 01-Jan-2027)
- Date: 2027-01-01
- Decision-makers: the project owner
- Decided in: issue #202, group 1 C (agreed 29-Dec-2026); built by #257
- Supersedes: the session lock of [ADR 0035](0035-the-scheduler-leader-row.md); its row, term and scan stay

## Context and Problem Statement

ADR 0035 picks the scheduling server by a Postgres session lock. A server whose process freezes while
its machine still answers keeps its connection, and with it the lock: no other server schedules until
someone stops it (#257). Keep-alives on the connection do not help, since the frozen process's
operating system still answers them.

## Considered Options

- A lease in the leader row, by the database's clock: taken once it has ended, renewed at each tick at
  the server's term.
- The session lock, with keep-alives and a shorter wait.
- The session lock, with a watchdog thread in each server that ends its session when its loop stalls.

## Decision Outcome

Chosen option: "a lease in the leader row", because a frozen server's lease runs out however its
connection fares, and the term check every decision already makes gains one condition.

- `fcon.scheduler_leader` gets `lease_ends_at` (a migration that only adds). A server takes the turn
  only when it is empty or past, raising the term and naming itself; it renews it at each tick, fenced
  by its term, and at every decision's term check; stepping down empties it. The lease lasts 60 seconds,
  twelve ticks (the owner, 01-Jan-2027, recorded on #202). So long a lease rides out a slow database, a
  short network drop or a busy machine without needless handovers.
- `check_term` passes only while the term is in force and its lease has not ended, so a leader frozen
  past its lease writes nothing, whether or not another has taken over.
- A server that follows and finds nothing scheduled for three minutes logs it as an error, once while
  it lasts, naming the runbook's entry. The product has no alerts yet (#127); this is that alert's place.

### Consequences

- Good, because a frozen or vanished server is replaced within 60 seconds, with no operator.
- Good, because the turn no longer holds a connection open for a server's life.
- Bad, because a server killed without stepping down leaves the turn empty for up to 60 seconds; the
  lock freed it as soon as the database saw the session end.
- Rejected: keep-alives alone, which a frozen process's machine still answers; a watchdog ending the
  session, which a freeze of the whole process stops as well.
