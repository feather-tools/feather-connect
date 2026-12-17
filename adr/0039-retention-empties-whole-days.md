# 0039. Retention empties whole days with TRUNCATE, only when nothing in a day is still needed

- Status: accepted
- Date: 2026-12-17
- Decision-makers: the project owner
- Decided in: issue #37 (issue #31 point 10, rounds 1 and 2; ADRs 0014, 0023 and 0037)

## Context and Problem Statement

Record blocks, destinations' answers and the inbox are split by day so old days can go whole
(ADR 0023). The app's database role owns no table (ADR 0014), so it cannot drop a partition, and
a day may still hold a version a route, a hold, a set-aside record, a snapshot or a pin needs.

## Considered Options

- The leader's sweeper empties a day with `TRUNCATE` once every version in it may expire; the
  app's role is granted `TRUNCATE` on the days only; `fcon db upgrade`, as the owner, drops the
  empty past days.
- The app's role owns the day partitions and drops them.
- A separate retention command run by the host's scheduler as the owner.
- Deleting old rows in batches.

## Decision Outcome

Chosen option: the first. A day is emptied when, for every version with a block in it, every
delivery is done, the dataset's `keep-records` has passed since, nothing points to its records,
no pin is at or above its commit, and the snapshot's base covers it; its versions become expired
in the same transaction. Answers and inbox days follow their own keeping times; task log lines,
not split by day, are deleted in batches.

### Consequences

- Good, because expiry costs one statement per day, with no bloat, and runs without the owner.
- Good, because a stuck route or an open hold keeps its data, whatever its age.
- Bad, because one version still needed keeps its whole day, with every other tenant's blocks of
  that day.
- Bad, because the app's role can empty a day's blocks; it still cannot touch the audit log.
- Rejected: owning the partitions (the app could drop any table's days, the audit months
  included); a command outside the product (one more thing to install, Q-07); batch deletes
  (point 10's rejection).
