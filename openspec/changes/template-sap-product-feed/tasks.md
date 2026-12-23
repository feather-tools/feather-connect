## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A scenario project that starts a project from a template in an empty folder of the scenario's own (`fcon new --template <name>`), checks it, runs its tests and its flows with `fcon run`, its settings pointing at ERP 1 and the shop's database: the copy's local settings file and the shop's tables made with the copy's SQL (pages/template_project.py, building on pages/project_commands.py, pages/sap_project.py and pages/shop_database.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 project-commands: a project started from the template passes its tests at once
- [x] 2.2 project-commands: the copy is the developer's own package, its check listing its flows under the folder's name
- [x] 2.3 project-commands: a misspelt template is named with the templates there are, and nothing is written
- [x] 2.4 project-commands: a folder holding a project is left as it was
- [x] 2.5 sap-product-feed-template: the Espresso machine reaches the shop's database with its till barcode and its prices
- [x] 2.6 sap-product-feed-template: one customer's price stays out of the shop's database

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 `fcon new --template <name> [--package <name>]`: templates found by the entry point `fcon.templates`; the copy of `project/` with the module folder renamed, the module name replaced in text files and the package's name in `pyproject.toml`; refused, writing nothing: an unknown template (naming those installed), a folder holding a project, a file that exists, a path leaving the folder; the JSON answer's `package` and `files` (design 1, 2)
- [x] 3.2 The workspace member `packages/templates/fcon-template-sap-product-feed`: its `pyproject.toml` (its own version, no dependency on the product), the entry point, the module holding `project/`; the root `pyproject.toml`'s dev group installs it; deptry and the import contract still hold
- [x] 3.3 The template's project: `pyproject.toml` (fcon-sdk, both connector packages; the product's packages from the local index, `explicit`), `fcon.toml` (ERP 1's and the local Postgres's addresses, names and users; no secret), `fcon.local.example.toml`, `.gitignore`, `conftest.py` (design 4)
- [x] 3.4 The template's flows: `products` polled by SAP's change time, `prices` as a table of slices per sales area (1000/10, 2000/10), both flows `every 15m`; the routes `products-to-postgres` and `prices-to-postgres` (`upsert` by `product` and `price_key`) with their transforms: the till barcode, general prices only, each validity a row (design 3)
- [x] 3.5 The template's tests with simulated SAP records: written by key (no second row after a change), the till barcode picked (main of the base unit; else the base unit's first; else none), a special price left out, every validity of a general price sent, a slice per sales area, the schedules; they pass in a copy under `fcon test`
- [x] 3.6 The template's SQL: the tables `products` and `prices`, keyed for the upsert, and the note to run the Postgres package's record of changes beside them
- [x] 3.7 `scripts/product_index.py`: builds the product's wheels (fcon-sdk, fcon-cli, fcon-server, the connector packages) from the checkout and serves them as a flat package index on 127.0.0.1; its inner tests (design 4)
- [x] 3.8 The CI job: for each template in `packages/templates/`, `fcon new --template` into a fresh folder, then `fcon check` and `fcon test` there
- [x] 3.9 The template's README, the trial guide: start the simulator and the local index, copy, `fcon check`, `fcon test`, make the tables, `fcon run`, look at the tables; then `fcon build --bundle`, publish, install, switch, start a worker, set the connections, watch the dashboard and the tables; what differs on a second machine. Every step run on a clean copy in `D:\AS-WS1\Trials\_check-sap-product-feed\` (the manager, 23-Dec-2026: the owner makes their own copy in `sap-product-feed`), and fixed until it works
- [ ] 3.10 Docs: `docs/project-commands.md` (`--template`), `docs/requirements.md` § 7 (R1.7, R13.11, R13.18, R13.19 as they apply)

## 4. Completion

- [ ] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps, HTML report generated; CI runs the full suite
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package including the new one, pytest with 100% coverage)
- [ ] 4.3 The review, at most three rounds, its findings triaged; the PR body lists what was deliberately not handled
- [ ] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit
- [ ] 4.5 `openspec validate template-sap-product-feed` passes before the archive (without `--strict`: it reads fenced Gherkin scenarios as missing their steps, as for every change here)
