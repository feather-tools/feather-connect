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
| `pages/delivery_project.py` | The deliveries scenarios' project (orders, order lines, their routes), built with `fcon build` and recorded; its test warehouse, posting to files and misbehaving by marker files; for the pinned-lookup scenarios, the route "crm" and the dataset "customers" its transforms look up |
| `pages/events_project.py` | The events-and-readiness scenarios' project: the deliveries project extended, its orders read from the file, pushed as full events, pushed as trigger events fetched from a fake shop system (a JSON file, a down marker, a count of asks per order), or read by change time with a look-back; the order lines by shop and day, slow products, and the flows "daily-report" and "hourly-report" waiting with `fc.Ready` |
| `pages/event_commands.py` | `fcon data push <dataset> <file>` (events as JSON lines) and what the inbox holds (`fcon.inbox_event`, `fcon.inbox_event_id`, read from the scenario's database: no command lists it yet) |
| `pages/scenario_engine.py` | The server and the worker the events and readiness scenarios run on, started lazily on the project recorded last; the flows switched on, a dataset's settings, runs queued by hand |
| `pages/readiness.py` | `fcon readiness <flow> --json` and `fcon readiness close`, the runs readiness started (by their start key), and the server stopped while it fires (an exclusive lock on `fcon.run` holds the firing until the server is killed) |
| `pages/delivery_commands.py` | `fcon data deliver` and the ledger's commands beside it, a route's settings, and `fcon holds` |
| `pages/connection_project.py` | The connections scenarios' package "shop-flows" 1.0: the dataset "prices" read through the connection "erp-prices" (a base address with a default, a client id without one, a batch size on demand, the secret "erp-api-key"), whose test accepts one key and whose read logs the key and notes the base address and the key's digest |
| `pages/connection_commands.py` | `fcon connections list`, `show`, `set`, `clear`, `set-secret` (the value on standard input) and `test`, with the run's `FCON_ENCRYPTION_KEY` unless a scenario's server has none; their audit records, and a scan of every table of the scenario's database for a secret's value |
| `pages/connection_pages.py` | The dashboard's Connections list and a connection's page, on a server of the scenario's own started on its database (so the page and `fcon connections` read the same values): their captions, columns, labels and buttons, the Edit, Clear and Set or Replace forms, the refusals' alerts and statuses, the viewer and operators signed in to it, and a slowed server for the double click |
| `pages/connector_packages.py` | The connector-packages scenarios' connector packages: the till connector package (the stream "invoices", the operations "prices" and "stock", a connection with an address and the secret "api-key", a sign-in check and a check of a price write), the customer's own loyalty package (the stream "members"), and the fake till they talk to (a folder: invoices, prices, stock, the keys it accepts, the calls it answered) |
| `pages/connector_project.py` | The connector-packages scenarios' flow package "shop-flows", binding those packages by name: the packages installed into its `src` with `uv pip install --target`, its definitions written by the flow library and recorded, what the recorded catalog holds for a dataset or route (read from the scenario's database), loading refused, and a read run on a worker |
| `support/presses.py` | A hurried person's double press of a button, shared by Reload and Save |
| `pages/accessibility.py` | axe-core (WCAG 2.1 A and AA), put into the page by Playwright, never by loosening the app's content policy |
| `support/stack.py` | Starts and stops the servers and the run's database |
| `support/world.py` | The scenario's state: its pages, its HTTP client, a server started for it alone |
| `environment.py` | behave's hooks: boot once, one World and the page objects per scenario |
| `run_acceptance.py` | The single entry point: extraction, composition, behave |
