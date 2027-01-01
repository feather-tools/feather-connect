## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 `support/rates_api.py` stands in for the rates API; `pages/template_project.py` knows the template: its flow, route, connections and sides, and its table made with the copy's `sql/tables.sql`

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 currency-rates-template: the rupee's rates reach the database
- [x] 2.2 currency-rates-template: a new day, and the day before corrected
- [x] 2.3 releases: the Release 0.1.0 scenario lists the template (`pages/release_rehearsal.py`)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 `scripts/product_index.py`: the release's index pages, asked for again each time, built whatever `UV_INDEX` says; a project locks from it by `UV_INDEX` alone
- [x] 3.2 `packages/templates/fcon-template-currency-rates`: flow, `sql/tables.sql`, stand-in API and made-up rates, tests, README
- [x] 3.3 Workspace (`pyproject.toml`, `uv.lock`), Dockerfile, CI (deptry), `scripts/release.py` `TEMPLATES`, the CLI's template tests
- [x] 3.4 Docs: `docs/project-commands.md`, the getting started page, `docs/architecture.md`, `docs/requirements.md` § 7 (R1.7, R13.11, R13.17), AGENTS.md convention 9

## 4. Completion

- [ ] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps
- [ ] 4.2 Every end-of-change check of the Python column passes for the files the change touches, deptry per package; each template copied and checked (`scripts/check_templates.py`)
- [ ] 4.3 Review by another Claude model, at most three rounds, its findings triaged
- [ ] 4.4 The owner approves the proposal and the scenarios, and runs the template once against the real API
- [ ] 4.5 Sync the specs and archive the change as the branch's last commit
