## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 Page objects for the light systems: a program's calls to ERP 1 and POS 1 (sign-in, lists by page and changed since, one alone, sales, items and prices), and their control (`pages/erp_program.py`, `pages/pos_program.py`, `pages/*_control_api.py` rewritten)
- [ ] 1.2 A page object for a project started from either template, its example settings pointed at the scenario's simulator, Postgres database and DuckDB file (`pages/template_project.py`)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 erp-simulator: signing in by client details; materials and prices a page at a time; changed since; one alone; a sale posted, and refused for an unknown material
- [ ] 2.2 pos-simulator: signing in by refresh token; tokens a test makes expire; a refused refresh token; bills with their lines, a page at a time; changed since, a bill rung up by hand; items and prices kept
- [ ] 2.3 simulator: the scenarios whose words now say materials
- [ ] 2.4 erp-materials-to-pos-template: Masala tea reaches the till and the database; only a changed price is sent again
- [ ] 2.5 pos-sales-posting-template: B-0006 reaches all three; B-0007 waits for approval; the ERP failing holds back only its route; the price check
- [ ] 2.6 project-commands: the template scenarios on `erp-materials-to-pos`
- [ ] 2.7 oauth2-sign-in and connections: the connector packages the suite writes read POS 1's bills and ERP 1's prices in the light shapes (`pages/oauth2_packages.py`); every changed scenario passes

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 `fcon_simulator.tokens`: one grant per desk, tokens kept across a restart, refresh refused and tokens expired (design 3)
- [ ] 3.2 `fcon_simulator.erp`: materials, prices, sales received; the JSON list, one alone and the sale write (design 2); starting set of 5 materials and prices: FG-1001 Espresso machine 349.00, FG-1002 Coffee grinder 129.00, FG-1003 Milk frother 59.00, TEA-001 Masala tea 120.00, TEA-002 Ginger tea 110.00 rupees; `openapi.json` kept in step by its test
- [ ] 3.3 `fcon_simulator.pos`: items and prices received; bills and bill lines, a bill served with its lines, a line's change counted as its bill's (design 4); starting set: the 5 items and prices above, and bills B-0001 (2 TEA-001 at 120.00, 1 FG-1002 at 129.00: 369.00) to B-0005, only B-0001 selling TEA-001, none over 10,000; `openapi.json`
- [ ] 3.4 `packages/templates/fcon-template-erp-materials-to-pos` and `fcon-template-pos-sales-posting`: flows, example settings, SQL (bills with lines as JSON, the lines' view, the sales report, the price check; design 5, 6), simulated data, tests, README; workspace, CI, Dockerfile and `scripts/release.py` entries
- [ ] 3.5 Once fcon-ready-made-integrations PR 11 has merged: remove `packages/connectors/fcon-connector-sap-s4-cpi`, `packages/templates/fcon-template-sap-product-feed`, the SAP connector's acceptance pages and steps, and their workspace, CI, Dockerfile and release entries; the vendor names in `fcon_cli/project/` and `fcon_sdk/boundary/web.py`, and in the tests that use them
- [ ] 3.6 Docs: `docs/architecture.md` (the simulator's systems), `simulator/README.md`, `README.md`, `AGENTS.md` (convention 9 and the release steps), the compose files; `docs/requirements.md` § 1 and § 7 rows (R9.3, R13.8, R13.11, R13.16, R13.17, R13.18, R13.19, R13.20, R13.21, the M1 row); ADR 0063
- [ ] 3.7 No vendor name left outside accepted ADRs and archived changes: a search of the repository

## 4. Completion

- [ ] 4.1 Merge `origin/main`; move any new scenario of #207 that uses ERP 1 or POS 1 onto the light shapes, or list in the PR body what the light systems keep
- [ ] 4.2 Run the change's scenarios by name: every one passes, zero pending/undefined steps
- [ ] 4.3 Every end-of-change check of the Python column passes for the files the change touches, deptry per package
- [ ] 4.4 Codex review (`codex review --base main`), at most three rounds, its findings triaged
- [ ] 4.5 Review videos of the new and changed scenarios, copied to `D:\AS-WS1\Demos\feather-connect\issue-243-light-simulator\`; the owner watches them
- [ ] 4.6 Sync the specs and archive the change as the branch's last commit; then, in the main specs, the six scenario titles the deltas could not rename (materials, bills) and the Purpose of erp-simulator and pos-simulator rewritten for the light systems
