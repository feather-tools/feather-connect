## Context

The owner decided the change on 29-Dec-2026 (issue 209, candidate 1): one reader for what a hold
contains and one sender for what was approved, with the handling of holds from before the approval
gate removed; both sizes of hold stay, and every approval test passes unchanged. The design of the gate
itself is `openspec/changes/archive/2026-12-24-approval-gate/design.md` and ADR 0049; this change keeps
both and only moves code. Its own choices are below.

```mermaid
flowchart LR
  page["Hold's page, fcon holds, API"] -- "held_changes" --> reader["One reader<br/>(hold_changes)"]
  decide["Decision"] -- "waiting rows" --> reader
  reader -- "kept blocks" --> db[("kept_change_block,<br/>waiting_record")]
  worker["Worker"] --> gate["gate.judged"]
  gate -- "approved" --> approved["Approved.send"]
  approved -- "kept.approved_block" --> db
```

## Decisions

### 1. One reader gives a hold's kept changes in the order they would go, whichever its size

`hold_changes.held_changes(tx, hold_id, held_whole, start, limit)` gives each change still waiting with
where it is kept, from a place on, for a hold of records (through its waiting rows) or a delivery held
whole (through its kept blocks, one at a time, the deletes it skips left out). A page asks for a page and
one more; the groups and the dashboard's read of a hold ask for all. It replaces the page's two readers
and `hold_groups.all_of`, which read the same two ways in a different order (a hold of records by its
rows' ids). The order is now the same everywhere: the delivery's block, the kept block, its row. A group
is still named by where its first change is kept, and a decision finds it by any change of it, so a
group's name stays valid.

The rule that tells a whole delivery's kept blocks apart, "no waiting record names the block", is one
SQL condition in `kept` (`WHOLE_BLOCK`), and the sum of what such blocks hold one expression
(`whole_count`), used by the readers, the counts on the hold's page and list, and a delivery's list.

Rejected: a kept-change view in the database, a schema change that #266 would have to carry; and
leaving the two readers, the duplication the owner asked to remove.

### 2. What an approval sends is read by one function, and sent by `Approved` alone

`kept.approved_block(tx, delivery, number, size)` gives a block of what an approver let go: of a whole
delivery, its kept block `number` (with the deletes its destination skips); of a delivery released from
a hold of records, the kept changes released into it, by the order they would have gone. Each comes with
the delivery it was taken out of and its group's digest. `sending` turns them into changes in one place.
The gate answers `Approved` for every delivery an approver let go, and nothing else sends approved
changes. `Approved` keeps the two comparisons of today: a whole delivery is compared with its
destination in full before its first write and waits again whole if a value changed; released records
are compared block by block, and a changed one waits again alone. That difference is the two sizes'
promise (ADR 0049), not a second sender.

Rejected: one comparison for both sizes, block by block, which would send part of a whole delivery that
an approver approved as one before finding a later value changed.

### 3. Holds made before the gate are not handled at all

Every hold now keeps what it waits with (the gate has done so since 24-Dec-2026), and no database has
to survive (the owner, 29-Dec-2026). So the approval "with nothing kept", which held a delivery again,
goes, with its reason; so do the hold page's note that changes were not kept, its counts of them, and
the fallbacks for a waiting change without a kept copy (a group's place, a delete told from the kept
change). A waiting row of a hold is read with its kept block, never without. The columns stay nullable
until the one starting schema (#266); the foreign key that clears a dropped block's link stays, as a
decision drops blocks while released rows keep their history.

Rejected: keeping the fallbacks as harmless, which is what left four paths; tightening the columns now,
a contract migration that #266 does in one step.

## Risks

- Moving the readers could change which change names a group, or the order of a hold's changes on a
  page. The existing tests and the approval scenarios pin both; they pass unchanged.
- Undone by reverting the PR: no data changes shape.
