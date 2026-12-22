## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [ ] 1.1 ERP 1's new questions for a program (a page object): read a product with its details, read after a key in an order, ask an iFlow about itself, see who gave an answer, read the signed pushes a test's receiver got (pages/erp_program.py, support/hub_receiver.py)
- [ ] 1.2 A scenario project that installs `fcon-connector-sap-s4-cpi` into the flow package "shop-flows", binds the streams "products" and "prices" through the connection "shop-erp" (prices as a polled dataset, a dataset split by sales area, and a pushed dataset taking ERP 1's pushes), records it, sets the read side, runs, tests the connection and builds the iFlow archive (pages/sap_project.py, as pages/postgres_project.py)
- [ ] 1.3 The acceptance stack starts ERP 1 with the webhook secret the scenarios set in the hub (support/stack.py, support/simulator.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 sap-s4-cpi-connector: products read with name, barcode, sales areas and tax
- [ ] 2.2 sap-s4-cpi-connector: only the products changed since the last read are a change
- [ ] 2.3 sap-s4-cpi-connector: prices of the default condition type, and of another the operator set
- [ ] 2.4 sap-s4-cpi-connector: prices split by sales area, one slice per store
- [ ] 2.5 sap-s4-cpi-connector: a pushed price read at once
- [ ] 2.6 sap-s4-cpi-connector: a product and a price gone from ERP 1 deleted by the scheduled comparison
- [ ] 2.7 sap-s4-cpi-connector: ERP 1's call log shows only reads through the read iFlow
- [ ] 2.8 sap-s4-cpi-connector: a refused read names the integration layer, or gives SAP's message
- [ ] 2.9 sap-s4-cpi-connector: the connection's test checks the iFlow; an older iFlow is named
- [ ] 2.10 sap-s4-cpi-connector: the package builds the iFlow archive
- [ ] 2.11 erp-simulator: a product's details; each price's sales area; a read after a key
- [ ] 2.12 erp-simulator: an iFlow says its version and allow-list, the old iFlow 0.9.0; the ERP's refusal marked as the ERP's
- [ ] 2.13 erp-simulator: a price push is a signed event the hub's receiver takes (the modified scenario)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 ERP 1: product entries gain barcode, sales areas and tax, served as SAP's related records by `$expand` (nested `to_ProductUnitsOfMeasure/to_InternationalArticleNumber` included); price entries gain sales organisation and distribution channel; the starting set's new prices (FG-1001 in 2000/10, a ZPR1 price); the OpenAPI description (design 10)
- [ ] 3.2 ERP 1: `$filter` as a conjunction of `eq`, `gt`, `ge` on a kind's fields and the change time; `$orderby`; `_info` on each iFlow; `X-Fcon-Source: cpi` or `sap` on each answer; the failure scenarios `old-iflow` and `erp-refuses-products` (design 10)
- [ ] 3.3 ERP 1: the push as a hub event `{id, key, time, source, type}`, signed with `FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET` when set (design 6, 10)
- [ ] 3.4 The package's workspace member `packages/connectors/fcon-connector-sap-s4-cpi`: `pyproject.toml` (depends on fcon-sdk only), the `fcon.connectors` entry point, the package object with its capabilities and `sign_in=OAuth2(grant="client_credentials", ...)`; the root `pyproject.toml` runs and measures its tests; the import contract still holds
- [ ] 3.5 The connection's settings: base address, token address, client id, sealed client secret, language (`EN`), condition type (`PPR0`) (design 1)
- [ ] 3.6 The allow-list file and its reading: each entry point's calls and the iFlow version the package needs (design 4)
- [ ] 3.7 The OData client: the read entry point's address, the allow-list check before sending, `X-Correlation-Id` and `X-Fcon-Source`, OData V2 JSON (dates, decimals), key paging and `__next`, who refused and SAP's message cut to 300 characters (design 3, 4, 5)
- [ ] 3.8 The products source: read by change time with the look-back, `list_all`, `fetch`; records as design 2 says
- [ ] 3.9 The prices source: read by change time, `list_all`, `fetch` by the five-part key, the condition type from the settings, the option `sales_area`; records and key as design 2 says (design 6, 9)
- [ ] 3.10 The self-check: `_info`'s version and allow-list against the package's, then each service's `$metadata` (design 8)
- [ ] 3.11 The iFlow source (unzipped project, Groovy allow-list check, `_info`, entry points and roles) and the build module writing one zip with each entry point's parameters from the allow-list file (design 7)
- [ ] 3.12 Logs: a read's start with its correlation id; a failed read names the connection, the stream and who refused, never a token, a secret or a record's value
- [ ] 3.13 Docs: the package's README (streams and records, the connection, the CPI setup: importing the archive, the technical user with role `fcon.read`, the display-only SAP user; limits; support level; the trademark notice), `docs/architecture.md` (SAP through CPI), `docs/runbook.md` (a refused allow-list, an iFlow older than the package, a sign-in CPI refuses), `docs/requirements.md` § 7 (R13.8, R13.20, R9.3, R13.21), ADR 0047 accepted
- [ ] 3.14 At sync, the main erp-simulator spec's Purpose updated: several prices per product, sales areas, a product's details, the source header naming who answered
- [ ] 3.15 The hub issue for one dataset polled, compared nightly and pushed (proposed answer 1), filed in M1 and named as blocking #125, if the owner confirms the answer

## 4. Completion

- [ ] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps, HTML report generated; CI runs the full suite
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package including the new one, pytest with 100% coverage), and the simulator's own checks
- [ ] 4.3 The review, at most three rounds, its findings triaged; the PR body lists what was deliberately not handled
- [ ] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit
