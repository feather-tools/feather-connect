## 1. Holds from before the gate

- [x] 1.1 Remove the approval "with nothing kept" (`verdicts.approval_of`'s "not seen", the gate's `NOT_SEEN` branch) and its tests
- [x] 1.2 Remove the hold page's unkept count and note (`unkept_of`, `HoldReview.unkept`, `NOT_KEPT`) and their tests
- [x] 1.3 Read a hold's waiting rows with their kept block only; drop the fallbacks in `parts`
- [x] 1.4 Runbook: the section on going back to the version before the gate

## 2. One reader

- [x] 2.1 `kept.WHOLE_BLOCK` and `kept.whole_count`, used by every reader and count of a whole delivery's kept blocks
- [x] 2.2 `hold_changes.held_changes` for both sizes; the page, the groups and the dashboard read through it; `hold_groups.all_of` goes

## 3. One sender

- [x] 3.1 `kept.approved_block` for both sizes; `sending` converts them in one place
- [x] 3.2 The gate answers `Approved` for every approved delivery

## 4. Checks

- [x] 4.1 The approval tests of the server and the command line, unchanged but for the behaviour removed
- [x] 4.2 The approval scenarios
- [x] 4.3 Static checks, coverage of the touched files, `openspec validate`
