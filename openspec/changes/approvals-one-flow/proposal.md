## Why

Approvals grew in steps, each beside the last, so what a hold contains is read in several places, each
with its own branch for the two sizes of hold, and what an approver let go reaches the sender along
several paths, one of them for holds made before the approval gate existed. The owner chose to make it
one flow on 29-Dec-2026 (issue 209, candidate 1, build 5): one reader for what a hold contains, one
sender for what was approved, and no handling of holds from before the gate, since no database has to
survive the first release. Both sizes of hold stay: some records, or the whole delivery.

What people get: nothing they can see changes. Approvers, operators and the API behave as today; the
code that decides what an approval sends is in one place, so the next changes to approvals (#202's
items 12 to 14) touch one reader and one sender instead of four of each.

## What Changes

- **One reader** of a hold's contents, for a page of it, its groups and a decision alike, whichever
  its size; the rule that tells a whole delivery's kept blocks from records taken out of it is written
  once.
- **One sender path** for what was approved: both sizes of hold are read back by one function and sent
  by `Approved`, which compares them with the destination as today (a whole delivery before its first
  write, records block by block).
- **Removed:** the handling of holds made before the approval gate: an approval "with nothing kept to
  look at", held again before it is sent; a hold's page note that its changes were not kept; and the
  fallbacks for a waiting change with no kept copy. The runbook's section on going back to the version
  before the gate goes too.
- No migration: the columns stay as they are until the one starting schema (#266).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None: no promise to users changes. The approval scenarios (`openspec/specs/approvals`) must pass
unchanged, as must the server's and the command line's tests of approvals, except those of the
behaviour removed.

## Impact

- `fcon_server.delivery`: `kept`, `hold_changes`, `hold_groups`, `parts`, `hold_facts`, `sending`,
  `gate`, `approved`, `verdicts`, `listing`; `fcon_server.dashboard.hold_review`, `hold_list`;
  `fcon_server.hold_views`.
- Tests of the old format go with it; `docs/runbook.md`.
- How we will know it is broken: nothing new runs unattended. The approval scenarios and tests are the
  watch; the approvals log (`fcon.approvals`) is unchanged.
