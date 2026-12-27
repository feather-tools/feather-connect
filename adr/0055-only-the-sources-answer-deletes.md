# 0055. Only the source's answer for a record deletes it; sealing infers no delete

- Status: accepted (the owner, 26-Dec-2026)
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #164, design point 6 and the plan's question 3; built in issue #206

## Context and Problem Statement

Sealing a complete read deletes every present record that the read didn't list. An incomplete list so
deletes records that still exist, and an approver is shown a mass delete that isn't one. The owner
decided that a delete is checked at the source first (R3.34, convention 21).

## Considered Options

- The complete read itself fetches the records it lacked, before it ends; sealing deletes only what the
  source said is gone.
- Sealing infers the deletes and hands them to the inbox, which fetches them 500 at a time.
- A task and a table of their own for the checks.

## Decision Outcome

Chosen option: "the complete read fetches the records it lacked", because the checks then use what a
read has already: its host, connection, call budget, tries, blocks and one seal. In short:

1. When the list ends, the worker works out the records it lacked: present in the slice, last settled
   before the list was asked for, and not among the keys read. It fetches them in the same read.
2. A record found is stored as read; "not there" is stored as a delete. A failure for now is tried again;
   after the last try the record is kept and counted, and the read is sealed without it. No answer for good keeps the record and sets it aside as "fetch failed".
3. The answers are stored in the read's version, which the task's next attempt takes over, so a wait, a
   stop or a crash goes on from there.
4. More than 50 of the first 100 answers "still there": the read fails as incomplete, keeping nothing.
5. A source without `fetch` deletes nothing.

### Consequences

- Good, because sealing has one way to delete, and no list, however wrong, can delete by itself.
- Good, because all of a comparison's deletes are in one version, so the mass-delete limit and the
  approver see their true number.
- Bad, because what else a comparison found waits until its checks end, hours for a large mass delete.
- Bad, because connectors must have `fetch` for deletes to be found.
- Rejected: the inbox, as 50,000 deletes would pass the mass-delete limit in a hundred small versions.
