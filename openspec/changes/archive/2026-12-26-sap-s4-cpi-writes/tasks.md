## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 ERP 1's new questions for a program and a test (page objects): fetch a token and see its session, post a sales order with item prices, post a goods issue with a reference document, read documents by their reference through the write iFlow, read what ERP 1 holds of sales orders, material documents and item prices, switch on `answer-lost` and `csrf-token-expired-once` (pages/erp_program.py, pages/erp_control_api.py)
- [x] 1.2 The scenario project grows a flow that posts the sales of "shop-erp": a dataset "sales" a scenario fills (the sale INV-000001 and the others it names, and a later version of one), a route transform mapping a sale to a sales order (with its PPR0 price) and to a goods movement (plant 1010, storage location 101A, movement type 251), routed to the operations "sales_orders" and "goods_movements"; the write side set as an operator sets it; what each delivery says of each change read with the delivery commands (pages/sap_project.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 sap-s4-cpi-connector: a sale posted as sales order 1000000001, its number kept by the delivery
- [x] 2.2 sap-s4-cpi-connector: the sales order keeps the price charged at the till
- [x] 2.3 sap-s4-cpi-connector: the sale's goods movement, material document 4900000001
- [x] 2.4 sap-s4-cpi-connector: a lost answer leaves one sales order and one material document
- [x] 2.5 sap-s4-cpi-connector: two documents found for one sale fail the posting, naming both
- [x] 2.6 sap-s4-cpi-connector: a sale numbered beyond 16 characters refused for the goods movement
- [x] 2.7 sap-s4-cpi-connector: a sale of FG-9999 refused with SAP's message, INV-000001 posted
- [x] 2.8 sap-s4-cpi-connector: a posted sale changed later refused, naming sales order 1000000001
- [x] 2.9 sap-s4-cpi-connector: a token expired once is fetched again; refused twice, the posting fails
- [x] 2.10 sap-s4-cpi-connector: CPI's allow-list refusing the posting is named
- [x] 2.11 sap-s4-cpi-connector: ERP 1's call log shows each operation's token fetch then its post, through the write iFlow
- [x] 2.12 sap-s4-cpi-connector: the connection's test on the write side; the older iFlow named against 1.1.0
- [x] 2.13 sap-s4-cpi-connector: the archive's write allow-list and its write user
- [x] 2.14 erp-simulator: documents found by reference; item prices kept; token with a session; answer lost; token expiring once; iFlows say 1.1.0; postings meet the failure scenarios (the modified one)

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The kit: `WebAnswer` keeps repeated headers, `set-cookie` joined by a line break, others by `, ` (design 6), with its inner test in fcon-sdk
- [x] 3.2 ERP 1: `ReferenceDocument` (16) on a goods movement; `to_PricingElement` on a sales order item, kept and served by `$expand`; `$filter` by `PurchaseOrderByCustomer` and `ReferenceDocument` through the write iFlow; the session cookie on a token fetch; the scenarios `answer-lost` and `csrf-token-expired-once`, each switching itself off; version 1.1.0; the OpenAPI description (design 9)
- [x] 3.3 The allow-list file: iFlow version 1.1.0, the write calls (GET and POST of `A_SalesOrder` and `A_MaterialDocumentHeader`) (design 7)
- [x] 3.4 The OData client's write half: `send` of a POST with a JSON body through the write entry point, the allow-list checked first, the token fetch keeping the token and the cookies (design 2), a refused token fetched again once
- [x] 3.5 The operations `sales_orders` and `goods_movements`: the record's shape check, the reference set from `change_id` and its length, a known destination id refused, a never-posted delete `already_current`, SAP's 400/404/409/422 refusing the change, every other refusal failing the block, the outcome's destination id (design 1, 3, 4, 5); `repeat_safe="search_first"` with `find()` (design 3); the package's capabilities
- [x] 3.6 The self-check's write side: `_info`, then a token fetch on each operation's entity set (design 8)
- [x] 3.7 The iFlow source: the write entry point's sender and receiver headers, the parameter `S4_WRITE_CREDENTIAL` (`FCON_S4_WRITE`) on its receiver, and the build's defaults (design 7)
- [x] 3.8 Logs: a block's start with its correlation id; no token, cookie, secret or record value in a log line or a reason
- [x] 3.9 Docs: the package's README (the two operations and their records, repeat safety, what is refused, the CPI setup of role `fcon.write` and the write SAP user's rights), `docs/runbook.md` (a refused security token, a sale refused by SAP, a posted sale that changed, two documents for one sale), `docs/requirements.md` § 7 (R13.8, R13.20, R13.21)
- [x] 3.10 At sync, the main sap-s4-cpi-connector spec's Purpose: the connector posts sales; the write entry point lets the postings through

## 4. Completion

- [x] 4.1 Run the change's scenarios by name: every one passes, zero pending/undefined steps, HTML report generated; CI runs the full suite
- [x] 4.2 Every end-of-change check of the Python column passes for the files the change touches (ruff, format, pyright strict, vulture, deptry per touched package, the touched tests with 100% coverage of the changed code), and the simulator's own checks
- [x] 4.3 The review, at most three rounds (five, the fourth and fifth at the owner's request), its findings triaged; the PR body lists what was deliberately not handled
- [x] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit
