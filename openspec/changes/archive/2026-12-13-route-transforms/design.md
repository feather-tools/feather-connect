## Context

Issue 55 is #49's build 6 for routes. The contract is #49 (round 3's interfaces as amended by
rounds 4-6). Much of the plumbing exists already: `Route.transform` and `Flow.route(name)` are
declared; `fcon_core` has `change_id(key, index)` and `idem_key(block key, change id)`; the cross-reference stores a destination id per change id; the
host's `ctx.lookup` sends a `lookup` frame. What is missing: nothing runs route transforms, every
change id has index 0, a delete is never expanded to its
pieces on the server, the server answers every lookup with "not built yet", nothing pins a looked-up
dataset, there is no `transform_table`, and `fcon check` has no `transform_version` warning.

Derived datasets (`Query`, R4.4) are out: their SQL needs DuckDB, so they move to issue 56 (owner,
issue 55, 13-Dec-2026).

```mermaid
flowchart LR
  subgraph Supervisor["Supervisor (server, worker)"]
    S1[stored changes of a block<br/>+ last content of deleted keys<br/>+ stored pieces per key]
    P[(lookup pins)]
    L[answer lookups<br/>as of the pinned commit]
    R[record pieces' outcomes<br/>and payloads in the ledger]
  end
  subgraph Host["Package host"]
    T[route transforms<br/>record, then table]
    D[piece deletes<br/>fcon_core]
    W[find / write]
  end
  S1 -- deliver frame --> T --> D --> W
  T -- lookup frame --> L
  L --- P
  W -- outcomes + pieces sent --> R
```

## Goals / Non-Goals

**Goals:** route transforms (record and table) on both engines through the same `fcon_core`
rules; splits with their own change ids, keys, outcomes and destination ids; piece deletes; deletes
through route transforms; lookups pinned per delivery and per read, recorded; the
`transform_version` warning.

**Non-Goals:** derived datasets and SQL transforms (issue 56); resending records when only the
looked-up data changes (#49 round 1, level 3); a permission rule for looking up another package's
dataset (#49, level 3); showing the pins on the dashboard (issue 86 may read them).

## Decisions

### 1. Route transforms run in the host, inside the deliver frame

The supervisor sends the block's stored changes, one per source key; the host runs the route's
transforms, then `find`/`write`, and answers with the outcomes **and the pieces it sent** (change
id, op, key, record), so the ledger keeps the exact payload per piece as it does today, and the
source keys its transforms skipped: the supervisor refuses an answer that leaves a source key
neither answered nor skipped. Block keys stay stable (#49 round 3): a block's pieces stay in that
block.

*Rejected:* a separate "transform" frame whose result the supervisor records before asking for the
write. It costs a round trip per block and gains nothing: a retry reruns the transform anyway, on
the same sealed block and the same pinned lookups, so it makes the same pieces.

### 2. Deletes are worked out in the host, by `fcon_core`, and only on an explicit signal

The owner's rule (issue 55, 13-Dec-2026): a filter never deletes. A route sends a delete only for a
deletion at the source or for a transform's `Delete()`. A record the transform skips, and a piece a
split no longer makes, stay at the destination as they were; their cross-references stay too, so a
later delete still reaches them. This matches #49 round 6 for a dataset transform's `Skip`, and
replaces the earlier rule that deleted a piece a record no longer made.

For each key the supervisor sends the stored pieces (the cross-reference's change id to destination
id map, already in `Change.dest_ids`). `Delete()` from a transform turns the change into a delete of
every stored piece, sent with no record; the transforms after it do not run. `Delete()` for one
piece of a split while another piece is kept fails the delivery: it is ambiguous, and failing is
the safe side. `Delete()` for a key never sent sends nothing. A source delete is sent with the key's last stored
content (the snapshot as of the version before), runs through the record transform once; `Skip`
skips every piece, a mapped delete is expanded to one delete per stored piece, and a list is an
error of the transform. The in-memory engine calls the same functions, so the two cannot drift; the
contract suite covers a piece that disappears (kept, then deleted with its key) and `Delete()`.

*Rejected:* deleting a piece a split no longer makes (the first build). A change in the transform,
or a filter, would delete at the destination with no one deciding it.

*Rejected:* a mass-delete guard here; it is issue 103.

*Rejected:* the supervisor working out piece deletes. It would need the transform's output first,
which brings back the extra round trip of decision 1.

### 3. Table transforms see upserts only, after record transforms

`@route.transform_table` gets one block's upserts as an Arrow table (after the route's record
transforms, if any) and returns a table. Rows are matched to change ids by the key column: the
n-th row of a key is piece n. Deletes pass through untouched, since a table cannot say "leave this
delete out" or carry last content. A table without the key column, or a key the block did not
have, fails the delivery as a programming error.

*Rejected:* letting the table transform see deletes as an extra column. It doubles the ways a
delete is handled, for no case the issue names.

### 4. A lookup pin is taken at the first lookup of each dataset, and kept in its own table

The hub cannot know which datasets a transform will look up without running it. So the first
`lookup` frame of a delivery (or a read) for a dataset pins that dataset's last commit number:
one row in a new `fcon.lookup_pin` (tenant, delivery or read, looked-up dataset, commit number,
the `snapshot_pin` that keeps that state readable), written with `ON CONFLICT DO NOTHING` on
(tenant, owner, dataset) and read back, so concurrent and later attempts get the same number. The
supervisor answers lookups with `snapshot.records_as_of` at that number, for the keys asked. A
retry, or an operator's retry, finds the pin; a replay copies the commit numbers of the delivery it
replays when it is made (#49 point 5: "retries and replays see the same state") and takes fresh
snapshot pins at them, since the replayed delivery's own were let go when it ended; if compaction
removed that state meanwhile, the lookup fails saying so. A read's pins are kept under the read,
whose sealed versions carry its id, so a read that seals several slices pins each dataset once
(#49 round 1: "a version records the commit numbers of what its dataset transforms looked up").
The snapshot pin is let go when the delivery ends applied, skipped, superseded, reversed or lost,
and when the read is sealed or cleaned up (a retry of the read pins the same commit again); the
row stays, saying what was looked up. A delivery that has ended, or a read sealed, looks nothing
up. The cost goes with the keys looked up, not the dataset's size: an attempt reads each key once,
with the other keys of the same lookup (`get_many` batches them), keeping only those keys while
it reads each slice, and answers a key asked again from what it read. The pin is taken in a short
transaction, apart from the read, so the delivery's row is never held while slices are read.

*Rejected:* pinning every dataset of the tenant when the delivery is made: it pins datasets no
transform reads, and blocks compaction for all of them. Also rejected: a declared list of lookups
on the route, which changes #49's interface.

### 5. The in-memory engine pins to the run's start

`RunContext.lookup(name)` reads a copy of the named dataset's state taken when the run starts
(#49 round 3); a test gives other datasets' records to the run.

### 6. `transform_version` warning compares code fingerprints with the last built catalog

The catalog gets a fingerprint of each dataset transform: a hash of its parsed source (`ast`), so
a comment or formatting change does not count. `fcon check` reads the newest catalog in `dist/`
(written by `fcon build`); when a transform's fingerprint differs and the dataset's
`transform_version` is the same, it warns. With no earlier build it says nothing. Route transforms
take no version: nothing they make is stored.

*Rejected:* a fingerprint file committed in the project. It is one more file to keep in step, and
the built catalog already records what was shipped.

## Threats (security-baseline)

- **Another tenant's data through a lookup.** The dataset name comes from package code. The
  supervisor resolves it only inside the task's tenant (convention 11), from the task's context;
  an unknown name is an error of the transform naming the dataset, never a hint of another
  tenant's. Tested.
- **A lookup reading too much.** Answers are batched per block and capped by the existing block
  size cap; a lookup returns only the asked keys.
- **Secrets in pieces.** The pieces the host returns go through the redactor like outcomes do
  today, before the ledger stores them.
- **A transform changing the key of a delete to another record's key.** Allowed by #49 (mapping
  the key); its pieces' deletes still use only the stored ids of the source key, so it cannot
  delete what this key never sent.

## Risks / Trade-offs

- [A transform that reads the clock or random values makes different pieces on a retry] → the
  stored ids still belong to the earlier pieces; a piece that disappeared stays at the destination
  until its key is deleted or a transform returns `Delete()`. Documented on the decorator.
- [A piece a split no longer makes stays at the destination with its last content] → accepted by
  the owner: a stale piece is safer than a wrong delete; `Delete()` removes a record on purpose.
- [Snapshot pins of failed deliveries are kept until the delivery ends otherwise] → retention
  (issue 37) clears them with the delivery; the pins are few (one per looked-up dataset).
- [A pin taken at a retry, not the first attempt, when the first never looked the dataset up] →
  accepted: the first attempt sent nothing that used it.

## Migration Plan

One expand-only migration: `fcon.lookup_pin`, indexed on (tenant, delivery), (tenant, read),
(tenant, dataset) and (tenant, snapshot pin). Nothing existing changes; the previous release ignores the table. A package
without route transforms behaves as today, so there is no flag: undoing the release leaves only an
unused table.

## Open Questions

None. The owner answered both questions on issue 55 (13-Dec-2026): derived datasets move to issue
56, and a route's `Skip` never deletes; a delete needs `Delete()` or a deletion at the source.
