# 0054. A slice may have one open read of each way at a time; sealing and commit numbers stay as they are

- Status: proposed (once accepted: accepted, supersedes ADR-0024)
- Supersedes: ADR-0024
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #164, design points 2 and 5; built in issue #206

## Context and Problem Statement

ADR 0024 lets a slice have one open read at a time, whatever kind. A full comparison can take an
hour, and until it is sealed the slice's events, polls and syncs by id would wait, against Q-01. The
owner decided that polls and events go on while a comparison runs. The lock was also what kept an
older read from being sealed over a newer one; ADR 0053 now does that.

## Considered Options

- One open read per slice and *way*: a batch read, a comparison, or a fetch by key.
- Any number of open reads per slice.
- One at a time, with the comparison cut into short reads that let others in between.

## Decision Outcome

Chosen option: "one open read per slice and way". In short:

1. The read lock is still an open version row with a lease, now unique per slice and way. Two polls,
   two comparisons, or two fetches of one slice never run together; one of each may.
2. A read run by a task takes its lock before it asks the source, whatever it then finds, and holds it
   until its last seal, also when it is sealed in parts.
3. Where a dataset's source can't fetch by key, a slice has one open read of any way, as before: nothing
   could settle which of two overlapping copies is newer.
4. A slice may have one open seal task of each kind, a run's and an event seal's, for the same reason.
5. Kept from ADR 0024, unchanged: sealing takes a transaction lock per slice, in id order; and the
   commit number comes from the dataset's progress row, taken last, so commits become visible in order.

### Consequences

- Good, because an event or a poll waits for a comparison only during its seal, not its read.
- Good, because the seal stays the one place where reads meet, one at a time.
- Bad, because the order of two reads must be checked in every seal; a way to seal without that check
  is a way for an older version to win.
- Rejected: any number of open reads, as two polls side by side only spend calls twice; and cutting the
  comparison up, as many sources can only be listed in one go.
