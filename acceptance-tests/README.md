# Acceptance tests

The scenarios in `openspec/**/spec.md` run here, against the real product: `fcon server`
started as a separate process on its own throwaway database, driven from outside through HTTP and
a browser. This is its own uv project (Python 3.14); it never imports the product's code.

## Run it

From the repo root, with the development database up (`docker compose up -d`):

```sh
ACCEPTANCE_PORT=19004 uv run --project acceptance-tests python acceptance-tests/run_acceptance.py
```

In PowerShell: `$env:ACCEPTANCE_PORT = "19004"; uv run --project acceptance-tests python acceptance-tests/run_acceptance.py`.

- `ACCEPTANCE_PORT` is the port of the run's server (default 8030). Each worktree that runs the
  suite at the same time as another sets its own: `19000 + <issue number>`.
- `ACCEPTANCE_ADMIN_DATABASE_URL` is the Postgres server the run makes its database on (default
  `postgresql://feather:feather@127.0.0.1:5442/postgres`, the development container).
- `ACCEPTANCE_PRODUCT=off` starts no product and makes no database, for scenarios that need
  neither, such as the simulator's: `ACCEPTANCE_PRODUCT=off ... run_acceptance.py -i simulator`
  runs with no Postgres. The browser starts only when a scenario first opens a page.
- The first time, install the browser: `uv run --project acceptance-tests playwright install chromium`.
- The deployment scenarios need Docker running. They build the image and start containers of
  their own (a Postgres 18 and the setup of `deploy/compose.yaml`), removed at the end. Without
  Docker they fail, saying to start it; they never skip.

What one run does:

1. Extracts the Gherkin of every `spec.md` into `.extracted/` (rebuilt each run, never edited)
   and composes the effective spec: the source of truth with the active changes applied.
2. Creates an empty database `feather_acceptance_<port>_<random>` and starts
   `uv run fcon server` on `ACCEPTANCE_PORT` with `FCON_DATABASE_URL` pointing at it, then
   waits until `/readyz` answers 2xx.
3. Runs the scenarios with behave. The outage scenario starts a second server of its own on a free
   port, given a database address where nothing listens, and stops it at the scenario's end.
4. Stops the servers (by process tree) and drops the run's database. The shared database server
   is never stopped.

Other ways to run:

| Command (after `run_acceptance.py`) | What it does |
|---|---|
| `--specs` | The source of truth only (`openspec/specs/`), without the active changes |
| `--print-locations` | Lists the scenarios that would run, runs nothing |
| `-i logs-and-health` | Only the features whose path matches (any behave option passes through) |
| `--dry-run` | Checks that every step has a definition, starts nothing |

`HEADED=1` shows the browser, `PWDEBUG=1` opens Playwright's Inspector, `VIDEO=1` records each
scenario, `TRACE=1` keeps traces of failed scenarios (always on in CI).

## Browser checks

- Chromium at the verifier's width (1280 px). The dashboard is built for laptops and desktops, so no
  scenario checks a phone-width screen (`world.use_phone()` stays from the pack for when one does).
- The computer's appearance is emulated as `prefers-color-scheme` (`world.use_appearance()`); a
  page is "dark" when its background's relative luminance is below 0.2, "light" above 0.8.
- Any error in the browser's console, or an uncaught error in a page, fails the scenario
  (`environment.py`, after the scenario). The browser's own "Failed to load resource" line for a
  page the scenario opened is left out: the steps check that page's status themselves.

## Reports

- `reports/behave-report.html`: the HTML report, written by every run (a run that stops before the
  first scenario writes a page saying so; the console says why).
- `reports/logs/<service>.log`: what each server printed.
- `reports/screenshots/`, `reports/traces/`, `reports/videos/`: failed scenarios' screenshots and
  traces, and the `VIDEO=1` recordings.

`reports/` and `.extracted/` are git-ignored.

## Layout

| Path | Holds |
|---|---|
| `steps/` | Step definitions: page-object calls and assertions only, no URLs, selectors or texts |
| `pages/` | Page objects: every route, label, selector and expected text (`monitor.py`: `/healthz`, `/readyz`) |
| `pages/sign_in_page.py` | `/`, `/sign-in`, its labels, button, refusal text, and the appearance check |
| `pages/not_found_page.py` | `/runs/42`, the "Page not found" heading and the link on to sign-in |
| `pages/dev_loop.py` | `fcon dev <flow> --env <name> --json` on the developer's own hub (the scenario's server as the environment "dev", with a worker), a fourth order added to the flow, and the two servers it refuses: one on another machine, and a protected one |
| `pages/delivery_project.py` | The deliveries scenarios' project (orders, order lines, their routes), built with `fcon build` and recorded; its test warehouse, posting to files and misbehaving by marker files; for the pinned-lookup scenarios, the route "crm" and the dataset "customers" its transforms look up |
| `pages/events_project.py` | The events-and-readiness scenarios' project: the deliveries project extended, its orders read from the file, pushed as full events, pushed as trigger events fetched from a fake shop system (a JSON file, a down marker, a count of asks per order), or read by change time with a look-back; sent by the shop's webhook (signed with the secret "shop_webhook" of the connection "shop-orders"); pushed by a shop that can list every order (`list_all()`), its flow on a schedule; or read from a shop that says the day is closed (`Block(closed_through=...)`, the time in `closed-through.txt`); the order lines by shop and day, slow products, and the flows "daily-report" and "hourly-report" waiting with `fc.Ready`; for several triggers (#207), polled by change time from a shop that also fetches and lists every order, with the shop's webhook (`pushes=`), a full comparison every night (`compare=`), both, or spread over two slices by their keys, and pushed orders spread over four slices, each read and list of the shop's system a line of `calls.txt` |
| `pages/event_commands.py` | `fcon data push <dataset> <file>` (events as JSON lines) and what the inbox holds (`fcon.inbox_event`, `fcon.inbox_event_id`, read from the scenario's database: no command lists it yet) |
| `pages/shop_webhook.py` | The shop's webhook: events posted to `/hooks/<dataset>` signed with `X-Fcon-Signature: sha256=<HMAC-SHA256 of the body>` under the secret, another secret or none, the answers kept (202 taken and repeated, 401 not-signed, 413, 400 naming the event); the operator setting the secret with `fcon connections set-secret`; the `fcon.webhooks` log line saying the secret is not set |
| `pages/scenario_engine.py` | The server and the worker the events and readiness scenarios run on, started lazily on the project recorded last; the flows switched on, a dataset's settings, runs queued by hand; a full comparison queued by hand (#207), a comparison missed while the server was down, the polls started by the schedule since a time, and whether a comparison was made since |
| `pages/record_sync.py` | The record-sync scenarios' hub (#208): the events project's orders delivered to the routes "warehouse" and "crm", an order the hub holds (pushed as a trigger event and delivered to both), what the shop's system has since (changed, forgotten, failing), syncs sent through `/api/v1/datasets/<name>/syncs` with an operator's or a viewer's token and with `fcon datasets refresh`, what each route was sent since, and the syncs (`fcon.sync_request`) and their audit records |
| `pages/sync_pages.py` | The dashboard's Sync by ID pages (#208): the form at `/data/<dataset>/sync` (Record ids, Force push, the routes to force push to, Reason, Sync), its refusals, the same form sent again as a reload would, the table "Recent syncs", and a sync's table "Answers" (Id, Answer, Sent to), read again each second until it answers |
| `pages/readiness.py` | `fcon readiness <flow> --json` and `fcon readiness close`, the runs readiness started (by their start key), and the server stopped while it fires (an exclusive lock on `fcon.run` holds the firing until the server is killed) |
| `pages/delivery_commands.py` | A delivery step: time passes and a worker on the project (`FCON_WORKER_RETRY_WAIT` 5 s) delivers what is due, then stops; the ledger's read-only `fcon data` commands; `fcon deliveries` (retry, skip, supersede, replay, reverse, send-again, dismiss, xref) with an operator's token; a route's settings; and `fcon holds` |
| `pages/price_flow_test.py` | The code of a developer's test of the flow "price-sync", its clearance items needing approval, run by `pages/flow_tests.py` |
| `pages/price_project.py` | The approvals scenarios' project, built on the deliveries project: the dataset "prices" (key `item`, split by store), its route "tills" (upsert, or replacing a store's prices as a whole; leaving out items not for sale, or not; turning prices into euros at the day's rate, or not; tills whose values the hub can read, or not; the rules and the precondition of the flow's own), the prices the source has now, read a whole store at a time with `fcon data read --complete`, and what the tills hold (`tills.json`) and were sent, in order (`received.jsonl`) |
| `pages/approvals.py` | What waits on a route: its approval set by an operator, its holds listed, shown (`fcon holds show --json`) and decided, whole or by rule or key, by an approver who may see personal data unless a step names another token; a hold's time moved back as days passing would |
| `pages/approval_rules.py` | The approval settings, modes and rules, each rule a name and its one line written with symbols (`price change > 30%`, `price < 1.00`), for the flow's code and the operator alike |
| `pages/waits_pages.py` | A route's What waits page: the choices ticked and unticked (Every delete, Every new record, Every update) with Save choices, the flow's required ones and the notice of "No approval"; the rules with symbols, and the rule maker (Column, Condition, Value, What waits, Try, Save <name>); and what a delivery sent |
| `pages/waiting_change.py` | One change of a hold, as `fcon holds show --json` answers it |
| `pages/order_ledger_project.py` | The approvals scenarios' project of orders sent to the route "ledger" as one line per item, built on the deliveries project: one order's lines wait and are approved together |
| `pages/connection_project.py` | The connections scenarios' package "shop-flows" 1.0: the dataset "prices" read through the connection "erp-prices" (a base address with a default, a client id without one, a batch size on demand, the secret "erp-api-key"), whose test accepts one key and whose read logs the key and notes the base address and the key's digest; for the webhooks scenario, instead the dataset "orders" sent by a webhook through the connection "shop-orders" (the secret "shop_webhook") |
| `pages/connection_commands.py` | `fcon connections list`, `show`, `set`, `clear`, `set-secret` (the value on standard input) and `test`, with the run's `FCON_ENCRYPTION_KEY` unless a scenario's server has none; their audit records, and a scan of every table of the scenario's database for a secret's value |
| `pages/connection_pages.py` | The dashboard's Connections list and a connection's page, on a server of the scenario's own started on its database (so the page and `fcon connections` read the same values): their captions, columns, labels and buttons, the Edit, Clear and Set or Replace forms, the refusals' alerts and statuses, the viewer and operators signed in to it, and a slowed server for the double click |
| `pages/package_pages.py` | The dashboard's Packages pages, on the environment's own server (the one `fcon publish`, `fcon install` and `fcon switch` ask): the packages with their state, the form that publishes a package file (or a file that is none) and may install it, what the package's page says after it, a file a viewer posts by hand, a package's facts and versions, Install pressed once or twice and its outcome waited for as the page refreshes itself, the confirmation of a switch and what stops one, Try again and Cancel, the refusals' alerts and statuses, a switch a viewer posts by hand |
| `pages/flow_pages.py` | The dashboard's Flows pages, on the scenario's own server beside `fcon settings`: the flows with their switch, schedule and last run, a flow's switch, its settings and their sources, the Edit and Use the code's value forms, a slowed server for the double click, a change a viewer posts by hand |
| `pages/workers_page.py` | The dashboard's Workers page: each worker, what it hosts and when it was last heard from, and the alert for a version no worker hosts, in the words `fcon workers` prints |
| `pages/connector_packages.py` | The connector-packages scenarios' connector packages: the till connector package (the stream "invoices", the operations "prices" and "stock", the general stream "report" and the general operation "sheet", a connection with an address and the secret "api-key", a sign-in check and a check of a price write), the customer's own loyalty package (the stream "members"), and the fake till they talk to (a folder: invoices, prices, stock, the keys it accepts, the calls it answered) |
| `pages/connector_project.py` | The connector-packages scenarios' flow package "shop-flows", binding those packages by name: the packages installed into its `src` with `uv pip install --target`, its definitions written by the flow library and recorded, what the recorded catalog holds for a dataset or route (read from the scenario's database), loading refused, and a read run on a worker |
| `pages/shop_database.py` | The Postgres-connector scenarios' shop database: a database of its own on the run's Postgres server (no TLS), made per scenario with a read user and a write user and dropped with them; its tables `orders` (with or without `updated_at`), `order_copy`, `order_log` and the record of changes made from the package's `change_table.sql`, or not; what its tables hold; the record of changes' times moved back as time passing would |
| `pages/template_project.py` | A project started from a template with `fcon new --template` ("erp-materials-to-pos", "pos-sales-posting", "table-to-warehouse", "api-to-warehouse", "webhook-to-api"), its files noted before each start; its example settings pointed at the scenario's simulator, shop database and an absolute DuckDB file (sales report or warehouse) in `fcon.local.toml`, its tables made with its own SQL; its flows run with `fcon run`, or on the hub (recorded, its connections set by command, a worker on its folder) where a later run, an approved hold or a signed webhook needs it; what POS 1, ERP 1, the shop's tables, the DuckDB report, the warehouse and the price check then hold |
| `pages/postgres_project.py` | The Postgres-connector scenarios' flow package "shop-flows", built on the connector-packages project: the workspace's `fcon-connector-postgres` installed into its `src`, the datasets "orders" (by change column, whole, or a table of slices by store) and "paid-orders" (a query), the routes "order-copy" (upsert or replace a slice, its deletes as chosen) and "order-log" (append), the connection "shop-db"'s sides set to the shop database's users, runs on a worker, their deliveries waited for, a reverse asked for with `fcon data reverse` |
| `pages/shop_file.py` | The DuckDB-connector scenarios' shop file: a DuckDB file in a temporary folder of the scenario's own, with `order_copy`, `order_log` and the record of changes made from the package's `change_table.sql`, or not, beside the till's file that holds the `orders` read; a report program, another process, that has the file open; what its tables hold |
| `pages/duckdb_project.py` | The DuckDB-connector scenarios' flow package "shop-flows": the Postgres one (`pages/postgres_project.py`) with `fcon-connector-duckdb` in its place, reading the orders through "till-file" and writing through "shop-file"; the datasets "reported-orders" and "store-totals" that read the shop's file back; a delivery that waits for a busy file; a MotherDuck database without its token, never called |
| `pages/package_index.py` | A package index of the scenario's own on 127.0.0.1 (PEP 691 JSON, else PEP 503 HTML), noting every path asked, serving a library with other contents or stopped when told; the wheels it serves ("tidy-dates 2.1", "fast-sums 1.0" for x86-64 only, the flow library's placeholder); the developer's index, which every project `fcon build` locks points at in its `pyproject.toml` |
| `pages/retired_role.py` | An install from before the developer role was retired: a database of the scenario's own, upgraded, then set back to before that upgrade (its row of `fcon.migration` deleted), a user and their token given the developer role in the tables; the roles kept after `fcon db upgrade`, and the audit records of both changes |
| `pages/package_publishing.py` | The package-registry scenarios: "shop-flows 1.3" built with or without its libraries, `fcon publish` (with a token, cut off halfway, the same file again), the team's own index listed with `fcon registry indexes`, publishing tokens, and what the registry and the audit log hold, read from the environment's database |
| `pages/host_isolation.py` | The host-isolation scenarios: a machine with a pool of host users (`FCON_HOST_USERS`) that the suite, never root, can't switch to, or a developer's with none; `fcon worker --check-isolation` and a worker refusing to start (the step that failed, `FCON_HOSTS_UNISOLATED=on`, at most so many tasks at once) or started unisolated, on the scenario's database through `pages/workers.py`; the list's `isolation`; the audit record's reason; and the dashboard's warning, read on the run's server after a live unisolated worker is added there (stopped at the scenario's end) |
| `pages/oauth2_packages.py` | The oauth2-sign-in scenarios' connector packages, which sign in with OAuth2 (`ConnectorPackage(sign_in=OAuth2(...))`, every call `ctx.http.signed_in`): POS 1's by refresh token (the stream "bills", the operation "prices" by material, the connection "shop-pos", `Bearer`), its variants for the refusals (a client secret as a plain setting, a secret for the access token, the token address in another setting), and ERP 1's by client details (the stream "prices" by material, the operation "sales" by bill, the connection "shop-erp", its write side signing in with the read side's client unless the operator sets its own); each task notes the digest of what it was given of each field, never a value |
| `pages/oauth2_project.py` | The oauth2-sign-in scenarios' flow package "shop-flows" (and "stock-flows", signing in to "shop-pos" another way): written per version, the packages installed into its `src`, recorded or refused; the sides set by the operator, at POS 1's token address or at one of the scenario's own; runs on one worker per version, what they read and tried; a price sent to POS 1; a local run; the token rows' audit records |
| `pages/connection_token.py` | A side's token row (`fcon.connection_token`, read from the scenario's database): whether it holds a good token, its time left, its failure; its times set as time passing would; and what POS 1 and ERP 1 gave, from their call logs |
| `support/token_address.py` | A token address of the scenario's own, on a free port: passes calls on to POS 1's, or gives a new refresh token each time, answers busy, gives 300-second tokens, refuses the client or the refresh token, or gives tokens POS 1 turns down; keeps every call |
| `pages/budget_project.py` | The call-budgets scenarios' package "shop-flows" 1.0: the datasets "orders" and "returns" read through the budget "shop-api" from the stub shop, a call at a time and a block after each call (so many calls, or pages and their orders' details; one call counted as 20), the dataset "stock-changes" sent by the flow "stock-sync" to the route "stock" through "shop-api", one call a change with its idempotency key; the flow of "orders" made high priority with `fcon settings set <flow> call-priority high`; the environment's server (its leader wakes budget waits) and one or two workers; reads and the delivery started and waited for until they settle, and their waits read from `fcon.task` (`waiting`, reason `budget`, `waits_for_budget`, `not_before`); the run's page's line "waiting for budget <name> until <time>" is read by `pages/run_monitoring.py` |
| `pages/budget_commands.py` | `fcon budgets set <name> [--per-second N] [--per-minute N] [--per-hour N] [--per-day N] [--reserved P] [--reason ...]`, `fcon budgets clear <name>` and `fcon budgets --json` (a list: `name`, `per_second`, `per_minute`, `per_hour`, `per_day`, `reserved_percent`, `used` by window length), sent to the environment with an operator's token; a change's audit record (`fcon.budget`, by the token, with its reason) |
| `support/shop_api.py` | The call-budgets scenarios' stub shop, on a free port of the scenario's own: answers every GET, applies a stock change posted to `/stock/<sku>` once per `Idempotency-Key`, and keeps each call with the second it arrived |
| `support/presses.py` | A hurried person's double press of a button, shared by Reload and Save |
| `pages/simulator_control_page.py` | The simulator's control page (`/`): ERP 1's card by its heading, its address, its switch "Automatic mode" and its pill "Flaky: <n> on"; its tabs chosen in the query (`/?erp-1=prices`), the tables "Materials", "Prices" and "Calls received, newest first", the buttons Edit, Save and Delete |
| `pages/simulator_control_api.py` | The simulator's control API for ERP 1 (`/api/systems/erp-1/...`): mode, rounds of automatic changes, failure scenarios by the spec's words, one at a time or every one at once, its flaky calls off and on, a price changed, a material deleted, reset, its OpenAPI description |
| `pages/erp_program.py` | A program calling the light ERP 1 (`/systems/erp-1/`): its sign-in by client details, the materials and prices read (a page at a time, changed since a time, one alone by material number), a sale posted by its bill; for the simulator's own scenarios, a read that signs in as it can first (a failure scenario may refuse the sign-in too) |
| `pages/erp_control_api.py` | The control API for ERP 1 (`/api/systems/erp-1/...`): started alone, a material by its name, what it holds of a material's name and price, the sales it was sent, its own failure scenario by the spec's words |
| `pages/pos_program.py` | A program calling the light POS 1 (`/systems/pos-1/oauth/token`, `api/bills`, `api/items/<material>`, `api/prices/<material>`, `Authorization: Bearer`): an access token for its refresh token, the bills with their lines read (one alone, since a noted time, page by page), items and prices sent |
| `pages/pos_control_api.py` | The control API for POS 1 (`/api/systems/pos-1/...`): started alone, its failure scenarios by the spec's words, the items and prices it was sent |
| `pages/pos_control_page.py` | POS 1's card on the control page: a bill rung up with its lines through the add forms of its tabs Bills and Bill lines, and its tabs Items and Prices (`/?pos-1=items`, `/?pos-1=prices`): the tables "Sent to it: Items" and "Sent to it: Prices" |
| `support/simulator.py` | Starts `fcon-simulator` for a scenario on a free port with only the settings it names (stopped at its end), or runs it to its end and keeps its exit code and what it printed |
| `pages/accessibility.py` | axe-core (WCAG 2.1 A and AA), put into the page by Playwright, never by loosening the app's content policy |
| `pages/http_project.py` | The HTTP connector's scenarios' flow package "shop-flows": the dataset "orders" and the routes "prices-to-shop" and "orders-to-shop" through "shop-api", bound to the workspace's `fcon-connector-http` as the scenario's words say; each side's kind of sign-in set by command; what a read was given, stored, and what was set aside |
| `pages/crashes.py` | The crash scenarios' hub: its server, workers and database killed at a named moment and started again, the shop's signed events (answered, or not), the long comparison, the held price, and what the shop and the warehouse outside (`scripts/outside_systems.py`) then say took effect |
| `pages/crash_project.py` | The crash scenarios' package "crash-flows": orders by webhook, by a scheduled poll and by comparison, and prices that wait for approval; a copy of its folder for each worker, so a scenario knows which one to kill |
| `pages/sign_in_card.py` | The section "Sign-in" of a connection's page: each side's card, and the form that chooses its kind |
| `pages/flow_runs.py` | Running a connector's flow package, for the Postgres and HTTP scenarios: its runs, events pushed, deliveries, what its reads stored |
| `support/stack.py` | Starts and stops the servers and the run's database; every server, worker and command it starts may sign in over http (`FCON_SIGN_IN_ALLOW_HTTP=true`), the simulators' addresses being plain http |
| `support/world.py` | The scenario's state: its pages, its HTTP client, a server started for it alone |
| `support/json_shop.py` | The shop's JSON web API: its orders and prices, five ways its pages follow, each kind of sign-in, writes safe to repeat, and the faults a scenario sets |
| `environment.py` | behave's hooks: boot once, one World and the page objects per scenario |
| `run_acceptance.py` | The single entry point: extraction, composition, behave |
