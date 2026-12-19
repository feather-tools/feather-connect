## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A scenario project (a page object writing it): a generic till connector package (stream "invoices", operations "prices" and "stock", a connection class with an address and an "api-key" secret, `check` and `check_write`), served by a fake till system the scenario owns (a folder: invoices, prices, keys it accepts, the calls it answered); a second, customer's own "loyalty" package; the flow package "shop-flows" binding them; installed into the scenario's environment and recorded with `fcon catalog record` (pages/connector_packages.py, pages/connector_project.py; installed with `uv pip install --target` into the flow package's `src`, where a package host imports from, until #64)
- [x] 1.2 Page objects for `fcon connectors list | check`, the sides in `fcon connections show | set | set-secret`, and the Connectors pages (`fcon connectors check`, the sides and the self-check's lines: in pages/connection_commands.py; the till connection's sides and runs in pages/connector_project.py; `fcon connectors list` and the Connectors pages in pages/connector_listing.py, which keeps what each page showed as the browser moves on)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 connector-packages: a dataset reads a stream by name; a route writes an operation by name
- [x] 2.2 connector-packages: a dataset's own key wins over the stream's
- [x] 2.3 connector-packages: an option the package doesn't let a flow set is refused at load, naming the allowed
- [x] 2.4 connector-packages: the flow's own stream; a stream built on the package's (the built-on stream's read given the read side; checked headlessly, runs in CI)
- [x] 2.5 connector-packages: the customer's own package is used like a built-in one
- [x] 2.6 connector-packages: the catalog records the package version; a newer one shows in the next recorded version
- [x] 2.7 connections: the read and write sides set apart; the list counts both (steps/connection_sides_steps.py)
- [x] 2.8 connections: a read is given only the read side; masked in its log (the masked log is the unsided ERP scenario's, unchanged)
- [x] 2.9 connections: "write not configured" before any call (a price list of the flow's own sent through "prices", so the till is not called at all)
- [x] 2.10 connections: the self-check's lines; read side only; an operation not tried; the shared-key warning
- [x] 2.11 connector-packages: the listing from the command line and on the Connectors page (the owner chose a list plus a page per package, like the Connections pages; each Then step checks the command and both pages, every page checked for accessibility; steps checked by dry run, the pages by server-side tests and a headless script of the page objects' questions, no browser here; the scenario runs in CI; the independent verifier at 1280 px is still to run)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit in `fcon_sdk.kit`: `ConnectorPackage`, `Stream`, `Operation`, `Capabilities`, binding with options checked, `own_stream`/`own_operation` and `based_on`, the binding on the connector, the dataset taking a stream's key, change and shape; the version from the installed distribution; refusals with their fixes
- [x] 3.2 The catalog writer: a binding and its side on each connector item; `connector_packages`, written only when used, so other checksums are unchanged
- [x] 3.3 The migration (adds only): `fcon.connector_package_use`, `connection_test.lines`; recording stores the packages in use; the store's table descriptions (a definitions file's `connector_packages` kept whole and in the checksum when present, each item's name and version checked, once each)
- [x] 3.4 The server's connections per side: fields named `<side>.<name>`; a task's values for its side only, the prefix taken off; secrets sealed under the side's name (both sides named for every bound connector)
- [x] 3.5 The host: a side not configured fails before the first call; the self-check task finds the package by entry point, runs its lines under a time limit, masks them, warns on shared credentials (the warning added by the server; `fcon connectors check`; the lines in `fcon connections test | show`)
- [x] 3.6 The workspace: `packages/connectors/*` and `packages/templates/*` as members; the import contract that product packages never import them
- [x] 3.7 Tenants: another tenant's packages in use and test lines are never read (test lines: test_connections_viewing; packages in use: recorded in the recording's tenant, and read in the caller's only, neither another tenant's packages nor its flows, test_connector_packages_in_use)
- [x] 3.8 Logs: one `fcon.connectors` line per self-check and per refused binding, never a value
- [x] 3.9 Docs: `docs/architecture.md` (the six layers, the Connectors pages), `docs/runbook.md` ("read not configured", "write not configured", the shared-credentials warning, the `fcon.connectors` log lines), `docs/requirements.md` § 7 (R13.1, R13.6, R13.13 to R13.17, R13.20), the README (it has no flow example: a line on connector packages instead), ADR 0041 accepted

## 4. Completion

- [x] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated (19-Dec-2026, locally with videos: 309 passed; "Stopping mid-read" failed once on timing and passed re-run; connector and connections features 37/37 after the #141 fixes)
- [x] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package, pytest with 100% coverage)
