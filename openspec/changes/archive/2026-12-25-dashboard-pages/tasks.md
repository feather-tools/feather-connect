## 1. First-time setup: `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects for the Routes, Data, Administration and Overview pages; a dataset with a personal field

## 2. Step definitions: one task per group of pending steps; each fails for the right reason, then passes, then commit

- [x] 2.1 deliveries: a viewer is refused; the Routes page; pause and resume; a double click switches once; failures grouped; a delivery's answers
- [x] 2.2 deliveries: a set-aside record sent again once; dismissed only with a reason
- [x] 2.3 catalog-and-settings: a route's setting changed and cleared; a viewer sees a dataset's settings and changes none
- [x] 2.4 stored-data: the datasets and slices; a slice's versions; two versions compared, masked; a record followed; an unknown key
- [x] 2.5 users-and-access: an operator is refused; a user added; the only administrator; a token once; the audit log narrowed
- [x] 2.6 package-registry: an index added and removed; an address holding a password
- [x] 2.7 approvals: who may see the holds; the list; a hold's page and its groups; the confirmation; deletes on their own; a second press; values without the right; what waits, tried before it is saved; what was sent
- [x] 2.8 run-monitoring, events-and-readiness, call-budgets: the picture, the counts, the search, readiness, budgets

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The rights: four actions, and each page and action refused below its role
- [x] 3.2 The migration: a token's last use and the indexes the lists read by
- [x] 3.3 The menu's items, the tabs, the search box, and the settings' table and form shared with a flow's page
- [x] 3.4 The Routes pages (#174): lists paged by key, failures grouped, the actions at the version read
- [x] 3.5 The Data pages (#175): masking, comparing, following, each bounded
- [x] 3.6 The Administration pages (#176): users, tokens, audit log, registry, each change at the version read
- [x] 3.7 The Overview pages (#177): the picture, the counts, readiness, budgets, the search
- [x] 3.8 A person's right to see personal data, on the Users page and `fcon users`
- [x] 3.9 The Holds pages (#188): the list, grouping, ordering, a part of one kind, the confirmation; `fcon holds` by group; a route's `review`
- [x] 3.10 What waits and what was sent (#188): the settings with the 7 days beside each rule; a delivery's changes
- [x] 3.11 A lost password reset by an administrator (#176, the owner, 25-Dec-2026): the service, the Users page's
  form and `fcon users reset-password`, test-first, with the scenario "Ben's lost password reset on his page"

## 4. Completion

- [x] 4.1 The end-of-change checks (outside-in-tdd § Reconcile): ruff, pyright strict, vulture, deptry per package, pytest with 100% coverage, the dependency audit
- [x] 4.2 Docs: `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`, `docs/requirements.md` § 7
- [x] 4.3 The independent verifier's checklist, and the code and security review: three rounds, their findings triaged
- [x] 4.3a The pages looked at in a real browser at 1280 px, by an independent verifier (25-Dec-2026); then Codex, three
  rounds, and the owner's adversarial review, four rounds, its findings triaged (PR #192)
- [x] 4.4 Run the full suite: every scenario passes, zero pending or undefined steps; then refresh
  `acceptance-tests/feature-seconds.json` from its log, since this change's seconds are estimates
- [x] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos

At archive the delta merges the requirements only. Bring these up to date by hand in
`openspec/specs/`, where this change makes them untrue:

- `users-and-access`, Purpose: users are "looked after from the command line for now", and the pages
  "come later"; the pages exist.
- `stored-data`, Purpose: a developer follows records from the command line "until the dashboard's
  data pages" exist; they do.
- `server-commands`, Purpose: "administration stays on the server's machine"; it is on the dashboard
  too (ADR 0050), and still never a token's.
- `approvals`, Purpose, its last lines: they cover "part of R8.3"; the Holds pages complete R8.3.
