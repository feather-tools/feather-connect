## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [x] 1.1 Page objects for the Connections list and a connection's page; steps to sign in a viewer or two operators, and to slow the server

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 connections "A viewer is refused the Connections page"
- [x] 2.2 connections "The operator sees erp-prices in the list"
- [x] 2.3 connections "The code's base address and an unset key"
- [x] 2.4 connections "Editing the base address shows the operator as its source"
- [x] 2.5 connections "Clearing brings back the code's base address"
- [x] 2.6 connections "An edit without a reason is refused on the page"
- [x] 2.7 connections "Setting the API key on the page"
- [x] 2.8 connections "A change by command shows on the page"
- [x] 2.9 connections "A change on the page shows in the command"
- [x] 2.10 connections "The second of two operators' pages is refused"
- [x] 2.11 connections "A double click on Save sends one change"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 Views (decisions 2, 4): list rows, a connection's rows with source text, edit state, notices and refusals
- [x] 3.2 Routes (decisions 1, 3): GETs, the three POSTs, 303 on success, 400/409 with the page on refusal, 403 and 404
- [x] 3.3 Templates and the sidebar item; CSS for the forms and badges, as variables
- [x] 3.4 Docs: `docs/architecture.md`, `docs/requirements.md` § 7 (R8.5, R8.6), README if it lists pages
- [ ] 3.5 `openspec validate connection-pages --type change --strict` before archive
