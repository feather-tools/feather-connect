## 1. First-time setup

Skipped: `acceptance-tests/` already exists.

## 2. Step definitions — one task per pending step; each = fails for the right reason → implement → passes → commit

- [x] 2.1 dashboard-basics: `Given the user is signed in as "ann", <role>` for every role, widening today's administrator-only step — red → green → commit
- [x] 2.2 dashboard-basics: `Then the menu shows <items>` — the menu holds the planned items too, drawn without a link — red → green → commit
- [x] 2.3 dashboard-basics: `And the menu does not show <items>` — each item names the action its page needs, shown through `Who.may()` (design decision 1) — red → green → commit
  - [x] 2.3.1 (added) inner: the menu is grouped under headings (Monitor, Approvals, Configure, Build, Admin), and a group with no item the person may use is left out
- [x] 2.4 dashboard-basics: `Given the user is signed in as "ann", an operator with the approver grant` — `Who` learns the grant, read fresh with the role, and `Who.may("decide holds")` needs both (design decision 2) — red → green → commit
- [x] 2.5 dashboard-basics: `Then the menu shows <item> as not available yet, planned for <release>` — red → green → commit
- [x] 2.6 dashboard-basics: `And choosing <item> leaves the user on the same page` — red → green → commit

## 3. Completion

- [x] 3.1 `docs/requirements.md` § 7: R10.2 names #114 (convention 18)
- [x] 3.2 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated
- [x] 3.3 The end-of-change checks are clean (`outside-in-tdd` § Reconcile, Python column): ruff, pyright strict, 100% inner coverage, vulture, deptry per package
- [x] 3.4 `openspec validate menu-by-role --type change` passes (without `--strict`, whose scenario check cannot read fenced Gherkin)
- [x] 3.5 The independent verifier checks issue #114's checklist against the real UI at 1280 px, with keyboard use and the accessibility check (the UI route)
- [ ] 3.6 Review videos recorded and watched by the owner; specs synced and the change archived as the branch's last commit
