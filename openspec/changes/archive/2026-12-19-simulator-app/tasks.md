## 1. First-time setup: only what this change adds

- [x] 1.1 The `simulator/` uv project (its own workspace and lock file, tool settings extending the root's) and the `fcon-simulator` package, whose command starts the app and answers a readiness check
- [x] 1.2 `acceptance-tests/`: a helper that starts the simulator for a scenario on a free port and stops it after; page objects for the control page, the control API and a program calling a simulated system; `ACCEPTANCE_PRODUCT=off` to run without the product and its database

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 simulator "The simulator refuses to start in production"
- [x] 2.2 simulator "The page shows ERP 1's prices"
- [x] 2.3 simulator "A program gets the same prices as the page"
- [x] 2.4 simulator "A price changed on the page is read by a program"
- [x] 2.5 simulator "A deleted product is gone for a program"
- [x] 2.6 simulator "Products are added every second"
- [x] 2.7 simulator "Back in manual mode, the products stay as they are"
- [x] 2.8 simulator "A price changed by a test shows on the open page"
- [x] 2.9 simulator "Too many calls"
- [x] 2.10 simulator "Switched off, the calls are answered again"
- [x] 2.11 simulator "Only a share of the calls fail"
- [x] 2.12 simulator "The Coffee grinder's price is served twice"
- [x] 2.13 simulator "The page shows the item it was sent"
- [x] 2.14 simulator "The refused read shows among the calls"
- [x] 2.15 simulator "Reset brings the Coffee grinder back"
- [x] 2.16 simulator "Two runs from one seed end with the same prices"
- [x] 2.17 simulator "A deleted product stays deleted after a restart"
- [x] 2.18 simulator "The page shows a system failing on purpose at a glance"
- [x] 2.19 simulator "Every failure scenario on, for a quarter of the calls"
- [x] 2.20 simulator "Flaky calls off, the prices are read again"
- [x] 2.21 simulator "Flaky calls on again, the calls fail again"
- [x] 2.22 simulator "ERP 1's description names its sign-in and its read of the prices"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The kit's entries (decision 2): kinds, key, field kinds checked at the edge, add of a key that exists and change or delete of one that doesn't refused, the 10,000-entry cap
- [x] 3.2 Call faults (decision 5): each common scenario's answer, the share drawn from the seed, a plug-in's own scenario and its own answer to a common one, the call log's 200 limit
- [x] 3.3 Data faults (decision 5): late rows, rows deleted for good, keys rewritten, field added, field removed, burst of events
- [x] 3.4 Safety (decision 7, Threats): a change with a cross-site Origin refused; limits on share and interval
- [x] 3.5 Plug-ins (decision 2): found by entry point, picked by `FCON_SIMULATOR_SYSTEMS`, an unknown name refused at start; `SimulatedSystem.app()` serves a system alone
- [x] 3.6 Docs: `simulator/README.md` (running it, writing a plug-in), `simulator/compose.yaml` for a test environment, `docs/architecture.md`, `docs/requirements.md` § 7 (R9.3, R13.4, R13.9, R13.21)
- [x] 3.7 CI: a job that checks and tests `simulator/` (ruff, pyright, vulture, deptry, pytest at 100%)
- [x] 3.9 State kept in SQLite (decision 3): every change written under the lock, loaded at start, reset clears and writes the starting set, a module's own kept values, automatic mode resumed, a file in use or of another version refused, `FCON_SIMULATOR_DATABASE`
- [x] 3.10 One package (decision 2, ADR 0040): docs and comments say modules of `fcon-simulator`, not packages of their own
- [x] 3.11 The sample system removed (decision 2): its module, entry point, tests and acceptance page object; the kit's tests on a shop system of their own (`tests/shop_system.py`); the spec's scenarios on ERP 1 and POS 1
- [x] 3.12 The control page redesigned (decision 9): the strip, a card per system, pills, the mode switch, tabs kept in the query, redirects built from known names only, the Flaky and API tabs, no vendor's product name on any page
- [x] 3.13 Flaky calls (decisions 3, 5, 6): the master switch, kept in the state file (schema 3, a version 2 file migrated), on again at reset; every scenario set at once; both on the page and in the API
- [x] 3.14 Each system's description of its calls (decision 10): ERP 1's and POS 1's `openapi.json`, served by the API, listed on the API tab, an inner test that every route is described and every described call is a route
- [x] 3.8 `openspec validate simulator-app --type change --strict` before archive: no errors; `--strict` only flags the fenced Gherkin scenarios as missing WHEN/THEN bullets (spec-as-source)
