## 1. First-time setup: only what this change adds

- [x] 1.1 The ERP system's package under `simulator/packages/` (its own module and entry point, title "ERP 1"; folded into one package by 3.12), in `simulator/uv.lock`; `simulator/pyproject.toml`'s pytest test paths, coverage (`--cov` of both packages, 100%) and first-party names; a deptry step for the new package in CI's simulator job
- [x] 1.2 `acceptance-tests/`: this capability's steps; page objects for a program calling ERP 1 (sign-in, token fetch, reads, changes since a time, writes, its source header) and for a receiver standing in for the hub, run by the test on a free port; the simulator helper starts it with `erp-1` and the webhook's setting

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 erp-simulator "No Espresso machine without signing in"
- [x] 2.2 erp-simulator "The Espresso machine is among 5 products"
- [x] 2.3 erp-simulator "The Espresso machine costs 369.00 rupees from 2030"
- [x] 2.4 erp-simulator "Six new prices start within 30 days"
- [x] 2.5 erp-simulator "Only the Espresso machine's new price is read"
- [x] 2.6 erp-simulator "The Espresso machine reads 359.00 rupees"
- [x] 2.7 erp-simulator "Without a security token the Espresso machine stays at 349.00 rupees"
- [x] 2.8 erp-simulator "A change made meanwhile keeps the Espresso machine at 355.00 rupees"
- [x] 2.9 erp-simulator "With an expired security token the Espresso machine stays at 349.00 rupees"
- [x] 2.10 erp-simulator "No security token to change the Espresso machine while its fetch fails"
- [x] 2.11 erp-simulator "No Espresso machine while the allow-list refuses every call"
- [x] 2.12 erp-simulator "The business partners are refused"
- [x] 2.13 erp-simulator "The hub hears of the Espresso machine's new price"
- [x] 2.14 erp-simulator "The read of the Espresso machine shows "product-feed" as its source"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 Kit, a header in the call log (decision 8.1): `call_headers` kept on each call, cut to 200 characters, empty when not sent; a column per header on the page and `headers` in the control API's calls; a system without it unchanged
- [x] 3.2 Kit, events sent (decision 8.2): `Event`, `log_event`, `events()` newest first, the last 200, cleared by reset; the "Events sent" table for a system with `sends_events=True` only, refreshed with the live parts; `GET /api/systems/<name>/events` and the events in the whole state
- [x] 3.3 Kit, sending in the background (decision 8.3): `in_background` on one thread per system, in order, from a thread or the loop; a failing job logged and the next run; jobs not started dropped at reset; past 1,000 waiting refused
- [x] 3.4 SAP sign-in (decision 5): a token for any client credentials, its expiry on the clock, 401 without one or with an unknown or expired one, at most 1,000 kept, forgotten at reset
- [x] 3.5 SAP iFlows and allow-list (decisions 1, 6): each iFlow's paths and methods, anything else 403 in CPI's plain answer before the sign-in; the scenario `allow-list-refused`
- [x] 3.6 SAP reads (decision 2): OData V2 lists and single entities, `__metadata` and dates, the one filter form, `$top`, `$skip`, `$inlinecount`, `$select`, any other option refused 400; the system's OData answers to the common scenarios (429 with `Retry-After`)
- [x] 3.7 SAP writes (decisions 4, 5): `PATCH` of a product and of a price, 204 with the new ETag; 428 without `If-Match`, 412 when stale and with the scenario `stale-etag`; the CSRF fetch, 403 without or with a wrong token; the scenarios `csrf-fetch-failed` and `csrf-token-expired`; bodies checked, 400 saying what is wrong
- [x] 3.8 SAP entries (decision 3): the starting set; automatic mode's products and prices, valid from today up to 30 days ahead, from the seed
- [x] 3.9 ERP 1 webhook (decision 7, Threats): a price added or changed pushed once, in the body A7 gives, with `X-Fcon-Source: erp-1`; nothing on a delete; "not sent: no hub address" when unset; a refused or failed push recorded; an address that is not http or https refuses the start
- [x] 3.10 Docs: `simulator/README.md` (the kit's three additions, ERP 1 and its setting), `simulator/compose.yaml` (the setting passed through), `docs/architecture.md` (one line), `docs/requirements.md` § 7: R9.3 and R13.21 stay Partial, naming #132 done and #133 to come
- [x] 3.11 `openspec validate erp-simulator --type change --strict` before archive: no errors; `--strict` only flags the fenced Gherkin scenarios as missing WHEN/THEN bullets (spec-as-source)
- [x] 3.12 One package (R13.21, decision 1): the package folded into `fcon_simulator.erp`, its tests into `tests/erp/`, its entry point a line of `fcon-simulator`'s `pyproject.toml`; the workspace, lock file, coverage and CI's deptry step lose the second package
- [x] 3.13 Kept across a restart (decision 9): revisions and the last one given, events sent and call headers in the state file (schema 2); the sign-ins kept through `state.keep`, so a program signed in before a restart is still signed in after it

## 4. Sales orders and goods movements posted (decision 10, the user's ask of 18-Dec-2026)

- [x] 4.1 erp-simulator "A sale of 2 Espresso machines becomes sales order 1000000001"
- [x] 4.2 erp-simulator "Taking 2 Espresso machines out of stock becomes material document 4900000001"
- [x] 4.3 erp-simulator "A sales order naming FG-9999 is refused, and no sales order is made"
- [x] 4.4 erp-simulator "Without a security token no sales order is made"
- [x] 4.5 erp-simulator "While calls fail, no sales order is made"
- [x] 4.6 erp-simulator "The business partners are refused" (in place of the sales orders, now on the allow-list)
- [x] 4.7 Inner tests: the deep insert's every check (400, nothing kept), numbering and number ranges, `Location` and `ETag`, reads with `$expand` and `$select`, keys of two fields, the call faults, a full kind, a restart and a reset; automatic mode's documents; the allow-list's new methods and paths
- [x] 4.8 The new paths in the API description (`openapi.json`), by whoever owns it now: done: the paths are in erp/openapi.json
- [x] 4.9 A9 and A10 confirmed by the owner on #124: confirmed by the owner, 19-Dec-2026, on #124

