## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 `pages/template_project.py` knows the three templates: their flows, routes, connections and sides; the sample orders made with the copy's `sql/sample.sql`; the warehouse file made with the copy's `sql/warehouse.sql` and the DuckDB package's record of changes; the webhook's secret set and a signed webhook sent (`pages/shop_webhook.py`)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 table-to-warehouse-template: order 1001 reaches the warehouse
- [ ] 2.2 api-to-warehouse-template: Masala tea reaches the warehouse
- [ ] 2.3 webhook-to-api-template: Masala tea renamed in the ERP reaches the till
- [ ] 2.4 releases: the Release 0.1.0 scenario lists the three new templates (`pages/release_rehearsal.py`)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 `packages/templates/fcon-template-table-to-warehouse`: flow, example settings, `sql/sample.sql`, `sql/warehouse.sql`, simulated rows, tests, README
- [ ] 3.2 `packages/templates/fcon-template-api-to-warehouse`: flow, example settings, `sql/warehouse.sql`, simulated records, tests, README
- [ ] 3.3 `packages/templates/fcon-template-webhook-to-api`: flow, example settings, simulated records, tests, README with a signed webhook sent by hand
- [ ] 3.4 Workspace (`pyproject.toml`), CI (deptry per template), `scripts/release.py` `TEMPLATES`, the CLI's template tests
- [ ] 3.5 Docs: `docs/requirements.md` § 7 (R1.7, R13.11), `docs/architecture.md`, the README

## 4. Completion

- [ ] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps
- [ ] 4.2 Every end-of-change check of the Python column passes for the files the change touches, deptry per package; each template copied and checked (`scripts/check_templates.py`)
- [ ] 4.3 Codex review (`codex review --base main`), at most three rounds, its findings triaged
- [ ] 4.4 Review videos of the new scenarios, copied to `D:\AS-WS1\Demos\feather-connect\issue-59-templates\`; the owner watches them
- [ ] 4.5 Sync the specs and archive the change as the branch's last commit
