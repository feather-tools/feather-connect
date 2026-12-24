## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects for a dataset of prices split by store, its tills (200 items, readable or not, changed by hand), the route's rules and mode, holds shown and decided, and an approver with or without the personal-data right (pages/price_project.py, pages/approvals.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 approvals: normal changes and a few deletes go at once
- [x] 2.2 approvals: a mass delete waits while the rest goes; fewer than ten never count; the operator's limits (steps written, failing)
- [x] 2.3 approvals: a route that replaces a slice waits whole, for a mass delete, for items its transform leaves out and for one matching record; an emptied slice is cleared (steps written, failing)
- [x] 2.4 approvals: a rule holds what it matches, for each kind of rule; nothing to compare with; a rule that holds the whole delivery (steps written, failing)
- [x] 2.5 approvals: only what follows a waiting change waits behind it: the same item, a waiting department, a corrected price list; what waited behind goes next, after an approval and after a rejection (steps written, failing)
- [x] 2.6 approvals: approving sends what was shown, a split record's lines included; rejecting leaves the destination as it was; a rejected record sent again waits again (steps written, failing)
- [x] 2.13 approvals: approved changes go in their original order; a value changed at the destination is asked about again, and one already there is not sent (steps written, failing)
- [x] 2.7 approvals: the destination's own value, and the last value sent (steps written, failing)
- [x] 2.8 approvals: the designer's precondition, in a test of the flow; switched off by the operator (steps written, failing)
- [x] 2.9 approvals: the operator's override and its reset; a required rule, and a new version that asks for more (steps written, failing)
- [x] 2.10 approvals: no approval, every record, every delivery, by group, watch only (steps written, failing)
- [x] 2.11 approvals: a hold waiting too long; when a reason is needed (steps written, failing)
- [x] 2.12 server-commands: the existing hold scenarios, their holds now made at the first try; a hold shown, with and without the personal-data right; part of a hold decided (steps written, failing)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The migration (adds only): `kept_change_block`; the rule, group, change id and kept place of a waiting record; a delivery's verdict and its counts by rule; the content `kept`
- [x] 3.2 `fcon_sdk.core.gate`: the rule grammar, what each rule matches, the mass-delete limits, what is stricter; no database, no clock
- [x] 3.3 The flow library: `Route(approval=…)`, `@route.needs_approval`, their lines in the catalog; `fcon check` refuses a rule on a field that isn't a number
- [x] 3.4 The settings: the mode, the limits and the `approval-rule.<name>` settings; old values still taken; a required rule only stricter; a changed policy has waiting and failed deliveries judged again, none moved to held at once
- [x] 3.5 The host: the `shape` frame, unmasked, with each piece's absent fields; the `deliver` frame with ready pieces; the `current` frame; all checked as untrusted; the deletes of a destination that skips them dropped (#146)
- [x] 3.6 `Destination.current`, its test kit check, and the Postgres connector's; the last value sent, read from the ledger
- [x] 3.7 The deliver task: the full pass and its kept verdict, judging a block, holds committed before the write, a resumed attempt, a crash between the two; a whole delivery moved from applying to held, and its attempt and task ended; a hold made before this version kept and held once more; no catch-up for a held attempt; the listing's reason
- [x] 3.14 What waits behind: the changes of a waiting key or group taken out, released once the one in front is decided, the newest of each key; the ledger's move from held to superseded taken out again
- [x] 3.8 Kept changes: written in blocks, sent untransformed on approval, deleted only once rejected, replaced or in an ended delivery (a paused and a retried one included); one holding a secret set aside, or its delivery failed on a route that replaces slices
- [x] 3.13 The value read again just before an approved write: as seen, already there, changed, unreadable; a whole delivery sent back to wait
- [x] 3.9 Deciding by rule or by key at the hold's row version; two approvers at once; another tenant's hold
- [x] 3.10 The in-memory engine and `fcon data deliver` apply the same gate; the contract suite gets the shared scenarios
- [x] 3.11 Children kept waiting while their parent waits for approval; a rejected record sent again held again, its set-aside row closed
- [x] 3.12 The cost of the counting pass and of a large hold measured on 100,000 records: moved to #185 (owner, 24-Dec-2026)
- [x] 3.15 A hold's totals on every page, in a decision's confirmation and in its audit record: changes in all, new, updates, deletes, pages (owner, 24-Dec-2026)
- [x] 3.16 Budgets: the whole pass reads the destination only where the whole verdict needs it, a comparing rule that holds its group or delivery, or a route that replaces slices (owner, 24-Dec-2026; keeping reads across a wait is #186)

## 4. Completion

- [ ] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`, `docs/project-commands.md`, `docs/requirements.md` § 7 (R6.7, R6.14, R8.3, R9.2), AGENTS.md convention 14
- [ ] 4.3 The security checklist and the code review (AGENTS.md § Review guidelines), its findings triaged
- [ ] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps
- [ ] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
