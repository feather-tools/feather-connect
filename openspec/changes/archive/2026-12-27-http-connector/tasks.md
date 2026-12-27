## 1. First-time setup: `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A stub JSON shop in support/: orders and prices, the five page ways, changed since, one by id, writes with each repeat way, each sign-in kind, and its faults (a lost answer, a redirect, a stuck cursor, an echoed key)
- [x] 1.2 A project page object that installs `fcon-connector-http` into "shop-flows" and binds "orders", "prices-to-shop" and "orders-to-shop"
- [x] 1.3 The connection page object: a side's card, its form, the kinds

## 2. Step definitions: each fails for the right reason, then passes, then a commit

- [x] 2.1 sign-in-choice: the read side signs in with an API key; the form asks only for what the kind needs
- [x] 2.2 sign-in-choice: the orders are read by each kind
- [x] 2.3 sign-in-choice: a choice without its key; only the header changes; a new address, on the page and by command; another kind
- [x] 2.4 sign-in-choice: a redirect elsewhere; a plain http address; the password found nowhere; a refusal that repeats the key
- [x] 2.5 sign-in-choice: a key not set; a wrong key; the command line; a key kept as a plain setting
- [x] 2.6 http-connector: the records' place; every page way; more pages than the flow names
- [x] 2.7 http-connector: a broken page; a page seen before
- [x] 2.8 http-connector: only what changed; one by id; an error is no delete; the deleted mark
- [x] 2.9 http-connector: a missing record kept, and the check's warning
- [x] 2.10 http-connector: set, create, update, delete; every repeat way; a route that says none, or one that can't make a create safe
- [x] 2.11 http-connector: a record set aside; a busy shop; testing the connection
- [x] 2.12 connections: the orders read never holds the shop's key
- [x] 2.13 http-connector: a mistyped path for one order fails the page's test (the owner, 26-Dec-2026)

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 The kit: `SignInChoice` and its kinds, checked when made; `repeat_safe` per instance (design 1, 6)
- [x] 3.2 The web client and the wire: kinds, the reserved secret, masking, 401 by kind (design 2)
- [x] 3.3 The catalog: the choice checked when recorded, and compared between packages
- [x] 3.4 The connections service: the declaration in force, the one-transaction save, secrets removed with their kind, what a side lacks before any call (design 1, 3)
- [x] 3.5 The page and `fcon connections`; the checklist on #210
- [x] 3.6 The package: pages, records, changes, fetch, the mark, writes, its self-check, its contract tests
- [x] 3.7 Local runs and the test kit sign in by each kind; `fcon check`'s warning
- [ ] 3.8 If #206 is on `main` by then: a stream with `one=` read by full comparison, its scenario added to the specs first (design 4). Not on `main` on 26-Dec-2026, so nothing to do here; #206 switches it on
- [x] 3.10 The kit's `check_read`, the self-check's dataset lines, the server naming the datasets; the package's `check_read` (design 7)
- [x] 3.9 Docs: the package's README with the flow above, architecture, runbook, requirements § 7 (R13.3), ADR 0057 accepted

## 4. Completion

- [x] 4.1 The new scenarios pass by name, none pending; the touched files' tests, ruff, format, pyright, vulture, deptry clean
- [x] 4.2 The independent verifier's table against the checklist on #210, at 1280 px
- [x] 4.3 The code review, at most three rounds, triaged; the PR body lists what is not handled
- [x] 4.4 Videos of the new scenarios, watched by the owner (27-Dec-2026); then the specs synced and the change archived as the last commit
