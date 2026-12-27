## 1. Acceptance steps — one task per group of pending steps; each fails for the right reason, then passes

- [x] 1.1 approvals: a ticked delete and a chosen price rule both hold
- [x] 1.2 approvals: unticking goes back to the flow's own
- [x] 1.3 approvals: with no approval only what the flow requires stays ticked
- [x] 1.4 approvals: a rule saved in words is shown with symbols
- [x] 1.5 approvals: the 30% limit tried, through the rule maker (page object only)

## 2. Rules written with symbols — each arrives with the inner test that needs it

- [x] 2.1 `read_rule` reads `<`, `>` and `change >`, and still the earlier words, to the same rule
- [x] 2.2 `str(rule)` and the list of what a rule is give only symbols; errors, commands and docs follow
- [x] 2.3 Tests and scenarios that write a rule in words: moved to symbols, a few kept to pin the words

## 3. The What waits page

- [x] 3.1 The boxes: ticked from the rules in force, source, count ticked or not, required locked, greyed in "No approval"
- [x] 3.2 Saving the boxes: the fewest setting changes, each audited, a refusal told of
- [x] 3.3 The rule maker: columns from the last 7 days, conditions, value, what waits, the name made; Try and Save
- [x] 3.4 The rules table shows each line with symbols

## 4. Completion

- [x] 4.1 The checks for the files touched: ruff, pyright strict, vulture, deptry; the full suite runs in the merge queue
- [x] 4.2 Docs: `docs/server-commands.md`, `docs/project-commands.md`, ADR 0058 (proposed)
- [x] 4.3 The independent verifier at 1280 px, and one Codex review, its findings triaged
- [x] 4.4 The review videos of the new scenarios
- [ ] 4.5 `docs/requirements.md` § 7 and the change archived
