## 1. First-time setup

Skipped: `acceptance-tests/` already exists.

## 2. Step definitions — one task per pending step; each = fails for the right reason → implement → passes → commit

The grouping the owner confirmed on #114 (26-Dec-2026) replaced the issue's table. The mechanism built
for that table stays (groups, `Who.may()` per item, the right to decide holds read fresh); its steps for
greyed items and for the developer role go.

- [x] 2.1 dashboard-basics: `Given the user is signed in as "ann", <role>` for every role of the outline, with and without the right to decide holds — red → green → commit
- [x] 2.2 dashboard-basics: `Then the menu shows the groups <groups>, and no other` — red → green → commit
- [x] 2.3 dashboard-basics: `Then the menu's group <group> holds <pages>` — each item names the action its page needs (design decision 1) — red → green → commit
  - [x] 2.3.1 (added) inner: a viewer's menu is Monitor only, even with the right to decide holds
  - [x] 2.3.2 (added) inner: each Administration page, and the pages under it, marks its own item (design decision 3)
- [x] 2.4 Remove what nothing uses now: the greyed items' field, style and markup — refactor → commit

## 3. Completion

- [x] 3.1 `docs/requirements.md` § 7: R10.2 names #114 (convention 18)
- [x] 3.2 The new and changed scenarios pass, run by name, zero pending/undefined steps; the full suite runs once, in the merge queue (`AGENTS.md`, #193)
- [ ] 3.3 The end-of-change checks are clean: ruff, pyright strict, vulture, deptry per package, the migrations check, and the tests of the files the change touches, which cover those files whole
- [x] 3.4 `openspec validate menu-by-role --type change` passes (without `--strict`, whose scenario check cannot read fenced Gherkin)
- [x] 3.5 The independent verifier checks issue #114's checklist, as changed on 26-Dec-2026, against the real UI at 1280 px, with keyboard use and the accessibility check (the UI route)
- [ ] 3.6 Review videos recorded and watched by the owner; specs synced and the change archived as the branch's last commit
