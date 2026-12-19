## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A scenario project (a page object writing it): a generic till connector package (stream "invoices", operations "prices" and "stock", a connection class with an address and an "api-key" secret, `check` and `check_write`), served by a fake till system the scenario owns (a folder: invoices, prices, keys it accepts, the calls it answered); a second, customer's own "loyalty" package; the flow package "shop-flows" binding them; installed into the scenario's environment and recorded with `fcon catalog record` (pages/connector_packages.py, pages/connector_project.py; installed with `uv pip install --target` into the flow package's `src`, where a package host imports from, until #64)
- [ ] 1.2 Page objects for `fcon connectors list | check`, the sides in `fcon connections show | set | set-secret`, and the Connectors pages (none yet; the read side's secret is set by its server name, `read.api-key`, in pages/connector_project.py until the sides' page object comes)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 connector-packages: a dataset reads a stream by name; a route writes an operation by name
- [x] 2.2 connector-packages: a dataset's own key wins over the stream's
- [x] 2.3 connector-packages: an option the package doesn't let a flow set is refused at load, naming the allowed
- [ ] 2.4 connector-packages: the flow's own stream; a stream built on the package's (steps written; the built-on stream's read needs the read side, 3.4)
- [x] 2.5 connector-packages: the customer's own package is used like a built-in one
- [x] 2.6 connector-packages: the catalog records the package version; a newer one shows in the next recorded version
- [ ] 2.7 connections: the read and write sides set apart; the list counts both
- [ ] 2.8 connections: a read is given only the read side; masked in its log
- [ ] 2.9 connections: "write not configured" before any call
- [ ] 2.10 connections: the self-check's lines; read side only; an operation not tried; the shared-key warning
- [ ] 2.11 connector-packages: the listing from the command line and on the Connectors page (after the owner picks a mockup; then the independent verifier at 1280 px)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit in `fcon_sdk.kit`: `ConnectorPackage`, `Stream`, `Operation`, `Capabilities`, binding with options checked, `own_stream`/`own_operation` and `based_on`, the binding on the connector, the dataset taking a stream's key, change and shape; the version from the installed distribution; refusals with their fixes
- [x] 3.2 The catalog writer: a binding and its side on each connector item; `connector_packages`, written only when used, so other checksums are unchanged
- [ ] 3.3 The migration (adds only): `fcon.connector_package_use`, `connection_test.lines`; recording stores the packages in use; the store's table descriptions (reading a definitions file's `connector_packages`, kept whole and in the checksum when present: done)
- [ ] 3.4 The server's connections per side: fields named `<side>.<name>`; a task's values for its side only, the prefix taken off; secrets sealed under the side's name
- [ ] 3.5 The host: a side not configured fails before the first call; the self-check task finds the package by entry point, runs its lines under a time limit, masks them, warns on shared credentials
- [x] 3.6 The workspace: `packages/connectors/*` and `packages/templates/*` as members; the import contract that product packages never import them
- [ ] 3.7 Tenants: another tenant's packages in use and test lines are never read
- [ ] 3.8 Logs: one `fcon.connectors` line per self-check and per refused binding, never a value (the refused binding's line: done, with 3.1)
- [ ] 3.9 Docs: `docs/architecture.md` (the six layers), `docs/runbook.md` ("read not configured", "write not configured", the shared-credentials warning), `docs/requirements.md` § 7 (R13.1, R13.6, R13.13 to R13.17, R13.20), the README's flow example, ADR 0041 accepted

## 4. Completion

- [ ] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package, pytest with 100% coverage)
