## Context

A sealed version's row keeps `block_count`, how many stored blocks its read wrote
(`fcon.record_block`, any kind). The stored-versions change built `check_version_blocks()`, which
marks a sealed version lost (`sealed → lost`) when fewer are there, and the delivery ledger's
`mark_lost()`, which marks the version's deliveries lost. Nothing called them outside the tests.
The snapshot already refuses a version it finds missing blocks, but leaves it sealed. A delivery
of a version's changes reads whatever blocks are there and sends them as the whole version.

The issue's agreed design, as the owner answered it on issue 267 (31-Dec-2026): **check at use**.

> Go with check at use. #267 builds option C: no scan, no new command, no ADR

Before a delivery sends a version, and before a read uses one, the version's blocks are counted
against `block_count`. On a mismatch the version and its deliveries are marked lost, and the
mark says what to do. The other options on the issue were rejected: a command run after a
restore (A), the server checking every sealed version on its own (B), and both A and C (D). A
whole-database restore brings rows and blocks back together, so a scan would mostly find
nothing, and A and B need a scan across tenants.

```mermaid
flowchart LR
    deliver[Worker starts a delivery] -->|changes| check
    deliver -->|state| snap
    page[Pages, record as of,<br/>lookups] --> snap[Snapshot read of a slice]
    snap --> check["versions.whole_or_lost<br/>count blocks vs block_count"]
    check -->|whole| go[read goes on]
    check -->|missing| mark["mark version lost<br/>and its deliveries, with the reason"]
    mark --> refuse[VersionLostError:<br/>the use fails, naming what to do]
```

## Goals / Non-Goals

**Goals:** a version missing blocks is marked lost at its first use, with its deliveries, each
saying what to do; the mark holds when the use that found it fails.

**Non-Goals:** a scan, a command or a startup step (the owner's answer); a way back from lost (the
state machine has none); reading a slice as of a commit after a lost version, which stays
refused as stored-versions decision 9 says (see Risks).

## Decisions

### 1. The check counts first without a lock, and locks only to mark

A use counts the version's blocks with a plain query. Only on a mismatch does it lock the
version's row (`FOR UPDATE`), count again, and move it to lost. *Rejected:* locking the version
on every use, which would make every delivery attempt and page read queue on the version's row
for nothing; the second count under the lock makes the mark safe from a race.

### 2. The mark is written where the gap is found, and again after a rollback

The function that finds the gap marks the version lost in the caller's transaction, then raises
`VersionLostError` (a `SnapshotError`, so every caller that handles a refused read handles it
already). A page that catches the refusal and shows "not kept" commits the mark with its
transaction. Where the error ends the transaction instead (a worker's delivery, `fcon data record
--as-of`, a lookup), the code that catches it marks the version again in a transaction of its
own, through `check_version_blocks()`. That leaves a version already lost lost, and marks its
deliveries not yet marked. The deliveries are locked `SKIP LOCKED`: a delivery another
transaction holds is never waited for, since that transaction may itself hold a delivery of the
version and wait for the version's row (Codex review, round 1: two workers starting two routes
of one damaged version). A lost version refuses every use, so a delivery skipped is marked at
its own next use. *Rejected:* marking through a second connection from inside the read, which
can wait forever on a lock the read's own transaction holds, such as the delivery row a worker's
start locks; locking the deliveries in order while holding one, which still waits on the other
worker; and marking only at the outer boundaries, which misses every page that catches the
refusal.

### 3. Every reader of a version's blocks checks it

The check runs wherever the hub reads a version's own blocks, not through the snapshot alone: a
delivery of a version's changes at its start; a forced or released delivery's source versions,
before a block reads one of their records; the `fcon data` listing of a version's records and of
a record now; and compaction, which reads a slice's state to build its base (Codex review,
round 1). A released record read from a slice's state keeps the snapshot's `VersionLostError`, so
the worker marks it again. *Rejected:* the snapshot alone, which leaves the records of forced,
released and listed versions read as if whole.

### 4. A delivery that found its version lost fails first, then ends lost; an applied one stays applied

The worker fails the delivery and its task as a lasting error, as for any refused read, then
marks the version lost again, which moves the failed delivery to lost (any state may move to
lost). Only deliveries not started or ended are marked (waiting, held, failed). An applying one
is left to its sender, which may be sending a block right now: ended lost, it would let the
slice's next delivery start before that call returns (Codex review, round 3). Its sender fails it
at its next read of the version, or its next start does, and the worker then marks it lost. An
applied one keeps its state, so it still refuses the replay of an older version over what it sent
(convention 20; Codex review, round 2). *Rejected:* marking first, which leaves the worker trying
to fail a delivery that is already final; its next start would only end the task; and marking
applied deliveries lost too, which lets an older version be replayed over the newer one.

### 5. The reason names no record or slice

A lost delivery's `reason` says: "version N is lost: its stored records are gone from the hub, as
after a database restore. It is not sent, and the records it changed reach this route again only
when they change at the source; check with the destination's owner what it needs (runbook: A
version lost)". It does not tell the operator to read the slice again: a read of an unchanged
source finds every record unchanged and adds no version, so it sends nothing (Codex review,
round 2). A way to send a lost version's records again is the follow-up issue 279 (the owner,
1-Jan-2027: "go with B as a follow-up issue in M1.1"). It names no slice, so no value in a slice's name can reach
a viewer who may not see it; the delivery already shows its slice to those who may. *Rejected:*
the snapshot's message with the slice's name.

## Threats (security-baseline)

- **Tenant:** every count and move runs in the request's or job's transaction, scoped to its
  tenant (convention 11); nothing reads across tenants.
- **Input:** nothing new reaches the hub from outside; the check reads only the hub's own rows.
- **Data:** the reason holds a version number and fixed text, never a record's content or a
  slice's values. The audit records are the store's own for each move.
- **Denial:** a read can mark a version lost only when its blocks are really missing, counted
  again under the lock; it cannot be asked to mark one.

## Risks / Trade-offs

- [One extra count per version a use reads] → indexed by version; whole versions are never locked.
- [A read now writes] → only when the blocks are missing, once per version.
- [A slice whose state is read through a lost version stays refused as of every later commit, as
  stored-versions decision 9 says, so a route that replaces whole slices can't send that slice
  again, and building a base reads through it too] → the delivery fails as a lasting error that
  names the version and stays failed. A skip would make a catch-up from the same state, so the
  runbook says to leave it and tell the destination's owner. A way past it goes with issue 279.
- [A future retention job that removes blocks must expire the version first] → the check skips
  every version that is not sealed.

**Undoing it:** the change is code only, with no migration; reverting it brings back the old
behaviour. A version it marked lost stays lost, which is true of its data.
