## Context

Issue 131 (rating yellow, M1.1, owner 18-Dec-2026) left four design points open and said, for
this build, "since it is a simulator, do what is best, in autopilot mode" (the user, 17-Dec-2026).
Each point below is settled with the simplest option that fits the repo's ADRs and conventions;
the issue's agreed-design checklist repeats them as numbered points for the owner to confirm.

The simulator is a test tool: it holds no customer data, needs no database service, and never
runs in production. It must not change the product: its own uv project, its own lock file, not in
the product's image (ADR 0040). It is one package, `fcon-simulator`, and every simulated system is
a module of it (R13.21, owner 18-Dec-2026). On 18-Dec-2026 the user asked for its state to be kept
in SQLite, so it survives a restart (decision 3, changed). On 18-Dec-2026 the user asked for the
control page to be redesigned to approved mockups (a card per system, tabs, a flaky-calls switch,
an API tab with each system's description of its calls) and for the sample system to go, ERP 1
and POS 1 being the examples now (decisions 9 and 10, changed 2 and 5); the user wants neither
vendor's product name shown anywhere in the simulator's pages.

```mermaid
flowchart LR
    person["Developer or tester<br/>(browser)"] --> page["Control page<br/>/"]
    test["Acceptance or contract test"] --> api["Control API<br/>/api/systems/…"]
    connector["Connector under test<br/>(in a flow, or its own tests)"] --> sys["Simulated system's own API<br/>/systems/&lt;name&gt;/…"]
    subgraph sim["fcon-simulator (one process)"]
        page --> state["Each system's state<br/>in memory"]
        state -- "every change, under the lock" --> file[("SQLite file<br/>FCON_SIMULATOR_DATABASE")]
        api --> state
        sys --> faults["Failure scenarios<br/>and call log"] --> state
        auto["Automatic mode<br/>timer per system"] --> state
    end
    modules["Simulated systems: modules<br/>fcon_simulator.&lt;system&gt;"] -. "entry point<br/>fcon_simulator.systems" .-> sim
```

## Goals / Non-Goals

**Goals:** the app, its command, the control page and API, manual and automatic mode, the common
failure scenarios, the call log, reset with a seed, the production refusal, the shape a simulated
system is written in, the state kept in a SQLite file, and each system's description of its
calls. ERP 1 and POS 1 (#132, #133) are the systems the spec's scenarios use; the kit's own tests
use a small shop system of their own (`tests/shop_system.py`), shipped with no one.

**Non-Goals:** the ERP simulator (#132, ERP 1) and the POS simulator (#133, POS 1); saved scenarios,
a movable clock, export and import of a system's state (ideas the issue lists to weigh: none is
needed by #132, #133 or the tests yet); sign-in on the control plane (decision 7).

## Decisions

### 1. One process hosts every simulated system, each under its own address prefix

`fcon-simulator` starts one Uvicorn process on one port (`FCON_SIMULATOR_PORT`, default 8131;
host `FCON_SIMULATOR_HOST`, default `127.0.0.1`). Each simulated system answers under
`/systems/<name>/`; a connection's base address points there (for example
`http://simulator:8131/systems/erp-1`). The control page is `/`, its API `/api/`.

- Rejected: one process per system behind the control plane. It needs a supervisor, a port per
  system and a proxy or cross-process calls for the control plane, for no gain a test can see:
  connectors take a base address with a path.

### 2. A simulated system is a module of `fcon-simulator`: an entry point returning a `SimulatedSystem`

A simulated system is a module of the one package (`fcon_simulator.<system>`, R13.21 as the owner
worded it on 18-Dec-2026), listed by the package's own `pyproject.toml` as one entry point in the
group `fcon_simulator.systems`, pointing at a function that returns a `SimulatedSystem` built
with the kit (`fcon_simulator.kit`). (Until 18-Dec-2026 this decision made each system a package
of its own, `fcon-simulator-<system>`; the owner's R13.21 now makes them one package.) A system
declares:

- `name` (its address segment) and `title` (what the page shows);
- `serves`: the kinds of entry it holds and serves (`EntryKind`: a name, its key field, its
  fields, each `text`, `number` or `date`, and an optional `make(rng)` that makes a new one for
  automatic mode; without it the kit makes one from the fields);
- `receives`: the kinds of entry a program sends it, kept as received;
- `starting_set`: a JSON file in the package, `{kind: [entry, ...]}`;
- `routes(state) -> APIRouter`: its own API, the calls a connector makes, written with FastAPI
  against the `SystemState` the kit gives it (the entries served with the data faults applied,
  add, change, delete, receive, its seeded random numbers);
- `scenarios`: failure scenarios of its own beyond the common ones (decision 5), each a name,
  a label and how a call is answered while it is on.

The app finds the systems through the entry point group; `FCON_SIMULATOR_SYSTEMS` (a comma list,
default: every installed one) picks which run. The kit's `SimulatedSystem.app()` builds the
system alone as an ASGI app, with no control page, so a connector's own tests (#123 point 7,
#124 point 12) mount the same code in process: one code base, used by the app and by the
connector's tests. ERP 1 and POS 1 are registered the same way; POS 1 is the example the README
walks through. (Until 18-Dec-2026 a sample catalogue shipped as a system of its own, the example;
the user asked for it to go, since ERP 1 and POS 1 now show every part of the kit.)

A system's kinds of entry need names of their own, apart from each other and from the page's
fixed tabs (`received`, `sent`, `flaky`, `api`), since each names a tab and a query value
(decision 9); `SimulatedSystem` refuses a clash when it is built.

- Rejected: a package per system. The owner's R13.21 makes the simulator one package.
- Rejected: a list of systems in the app's code. The entry point group keeps the app free of any
  one system, and adding a system is a module and one line in `pyproject.toml`.
- Rejected: a system described in data only (a YAML of routes and answers). ERP 1's CSRF token and
  ETag, and POS 1's OAuth2 refresh, are behaviour, not data.

### 3. State is kept in a SQLite file, written on every change, reset from the starting set and a seed

Each system holds its entries, what it was sent, its last 200 calls, its mode, its scenarios and
whether its flaky calls are on (decision 5) in memory, behind one lock per system, and every change is written to one SQLite file in the same
step, under that lock, so the file always holds what the page shows. The file is
`FCON_SIMULATOR_DATABASE` (default `fcon-simulator.sqlite3` in the folder the simulator starts in;
`:memory:` keeps nothing, for tests). At start, a system the file holds takes up what it held:
entries with their change times, deletions, what it was sent, its mode and mix, its scenarios,
its last calls, whether its flaky calls are on, the count of entries made, and what a module keeps of its own (through the
state's `keep`, `kept` and `forget`); a system the file does not hold starts from its starting
set. A system left in automatic mode starts its timer again. Python's own `sqlite3` is used: no
new dependency and no service. The file opens in exclusive locking mode, so a second simulator on
the same file is refused at start, saying the file is in use; a file of another schema version is
refused, saying to delete it, unless a migration takes it up: the schema is version 3, and a
version 2 file gains the flaky-calls column (on) in place, by one `ALTER TABLE` run at open, so a
file kept before the flaky switch is taken up as it was. Not kept: the random numbers' place (after a restart they start
again from the seed, so a run that crosses a restart does not repeat; a reset does). Reset restores the starting set, manual mode, every
scenario off, the flaky calls on, nothing sent, no calls, and the random numbers from the seed (`FCON_SIMULATOR_SEED`,
default 131, or one given to the reset). Every entry carries when it last changed (the
simulator's clock) and deletions are remembered (with their time) unless "rows deleted for good"
is on, so a system can serve changes since a time. Keys may hold any character, `/` included
(sent as `%2F`), so the page's delete has its own address that no key can match. A failed
automatic round is logged in one line and the timer goes on. Every read and change takes the
system's lock, so a system's routes may be plain or async functions.

- Rejected: state in memory only (this decision until 18-Dec-2026). The user asked for the state
  to survive a restart, so a demo or a long manual test can stop and go on.
- Rejected: SQLite as the only copy, read on every call. Every read of the kit would become a
  query, for no gain a test can see; memory stays the working copy and the file its record.
- Rejected: a database service (Postgres, as the product uses). It would add a service to every
  test environment and couple a test tool to the product's database.

### 4. Its own pages, in the product's look, with HTMX for the live parts

The control page is rendered on the server with Jinja2, like the product's (ADR 0003), with its
own small stylesheet using the product's colour tokens (copied, so the simulator depends on no
product package), the product's strict content policy (no inline script or style, ADR 0007), and
forms that work without JavaScript. Its layout is decision 9. The tab shown (entries, what was
sent, calls, events) refreshes every 2 seconds through HTMX attributes, as ADR 0003 and AGENTS.md § Front end say a
refreshed part of a page is done; HTMX 2 is vendored as one file in the simulator's static files,
its version in the name, fetched once from the npm registry, with its indicator styles turned off
so the content policy holds. With scripts off, Reload shows the same.

- Rejected: building the page from the product's templates and stylesheet. It would make a test
  tool depend on the server package and change with it.

### 5. Failure scenarios: the common set from the kit, applied around every call

The kit applies the call faults before a system's own route runs, and logs every call after it:

| Scenario | Answer while on |
|---|---|
| refused call | 403 |
| failed call | 500 |
| slow call | answered after `slow_seconds` (default 5) |
| dropped call | the connection is closed partway through the answer |
| call limit reached | 429 with `Retry-After: 60` |
| sign-in expired | 401, "the sign-in has expired" |
| sign-in refused | 401, "the sign-in was refused" |

The data faults change what a system serves, through `state.served(kind)` and the automatic
changes: duplicates (an entry served twice), late rows (an entry changed in the last
`late_seconds`, default 30, is held back from reads, then served with its earlier change time),
rows deleted for good (a deletion leaves no trace for change reads), keys rewritten (an automatic
change gives an entry a new key in place), field added (each served entry carries an extra
field), field removed (each served entry lacks one non-key field), burst of events (each
automatic tick makes `burst_size`, default 50, changes).

Each scenario is on or off, with a share from 1 to 100 per cent of calls (100 by default), drawn
from the system's seeded random numbers, and says in a few words what it does (the page shows it
beside the scenario, and the API gives it as `description`). A system may add scenarios of its
own (ERP 1's stale ETag) and may answer a common one its own way (a body in its system's error
format).

Every scenario of a system can be set in one step: all on, all off, or one share for all. And each
system has one master switch, its flaky calls: off, no scenario applies, each keeping its setting
(on and share), so a person or a test can see the system answer cleanly and then switch the same
faults back on. It is on at the start and after a reset, kept in the state file (decision 3), and
the page's pill and strip say how many scenarios are in effect ("Flaky: 2 on", "Flaky: off").

- Rejected: faults chosen per request by a header from the caller. The connector under test must
  not change, so the fault is set from outside, on the control plane.

### 6. The control API mirrors the page

JSON under `/api/systems`: list, one system's whole state, set the mode (manual, or automatic
with an interval and a mix of adds, changes and deletes per tick), run automatic ticks now, set a
scenario (on, share), set every scenario at once (`PUT /api/systems/<name>/scenarios` with `on`,
`share` or both), switch the flaky calls (`PUT /api/systems/<name>/flaky`, `{"on": false}`), add,
change and delete an entry, read what was sent and the calls, reset, and the system's description
of its calls (`GET /api/systems/<name>/openapi.json`, decision 10).
The page's forms post to HTML routes that call the same service and answer with a redirect
(303, relative, as the product's do).

### 7. No sign-in on the control plane; it listens on 127.0.0.1 and refuses production

The simulator is a test tool on a developer's machine or a test network. It refuses to start
when `FCON_ENVIRONMENT` is `production` (the product's own setting), saying what is wrong and
what to do. It listens on `127.0.0.1` unless `FCON_SIMULATOR_HOST` says otherwise (a test
environment's compose file sets `0.0.0.0` inside its own network). Requests that change state and
carry an `Origin` from another site are refused, so a web page elsewhere can't drive it through
a developer's browser. A request whose `Host` is not this machine (`127.0.0.1`, `localhost`,
`[::1]`), `FCON_SIMULATOR_HOST` or a name in `FCON_SIMULATOR_ALLOWED_HOSTS` (a comma list, for a
test environment where connectors reach it as `simulator`) is refused with 400.

- Rejected: a sign-in or token. It would add a secret to every test environment and every test
  to guard data that is made up and reset at will.

### 8. Settings and errors without the product's packages

Settings come from `FCON_SIMULATOR_*` environment variables (convention 1), and `FCON_ENVIRONMENT`
for the refusal. The command reports a problem as the product's error helper does (what is wrong,
what to do, no traceback) with a small helper of its own, since it depends on no product package.

### 9. The control page: a strip, a card per system, tabs chosen in the address

Settled in autopilot from the approved mockups; the mockups' points the page does differently are
said here.

- A strip at the top has one chip per system ("ERP 1 · Manual · Flaky off"), a link to its card.
- A card per system, side by side where there is room and stacked on a narrow screen (flex-wrap,
  each card starting at 35rem wide); a wide table scrolls inside its card, never the
  page. The card's head: its title, a pill for its mode, a pill for its flaky calls, its address.
- A controls bar: the mode as a switch "Manual / Automatic", the mix's fields (every, adds,
  changes, deletes) only in automatic mode, and Reset.
- Tabs, as links rendered on the server with `aria-current="page"`: one per kind of entry it
  serves, one per kind it is sent, then Received (the calls it answered), Sent (the events it
  pushed and the hub's address, or "sends no events"), Flaky and API. A tab shows its count where it has one.
  The tab shown is kept in the address's query, one parameter per system, the first tab needing
  none (`/?erp-1=prices&pos-1=flaky`), so the page can be bookmarked and Reload keeps it, and
  every form posts back with the query and is redirected to it. The redirect is built only from
  the names of known systems and tabs, never from text a request sent, so it can lead nowhere
  else (no open redirect). An edited row, or a form that is refused, shows the tab it is on;
  Cancel goes back to the row's own tab.
- The Received tab lists the calls only (method, path under the system's address, source,
  answer, time). ERP 1 is sent no entries of a kind (a change arrives as a PATCH of a price), so
  its changes received show as its PATCH calls and in its Prices; POS 1's items and prices sent
  to it have tabs of their own, as in the mockup.
- The hub's address on the Sent tab is shown, not edited, as the mockup has it: it comes from the
  environment (`FCON_SIMULATOR_ERP_1_WEBHOOK_URL`) at start, and is shown without any user name,
  password or query it holds.
- The Flaky tab: a top bar with the flaky switch, All on, All off, and a "Share for all" field
  with Apply; then the scenarios grouped "Every system" (the common ones) and "This system only",
  each a switch, a line on what it does and its share; then Save. The share-for-all field starts
  at the share most scenarios have (100 on a tie).
- Switches work without JavaScript: the mode and flaky switches are buttons (`role="switch"`,
  `aria-checked`) in forms that post the other state; a scenario's switch is a checkbox drawn as
  a switch, and takes effect when the form is saved (the mockup's switches act at once, which
  needs a script).
- Every field has a real label, and focus is visible on every link, button and field.

- Rejected: tabs switched by a script. A link works without JavaScript, can be bookmarked and
  keeps the state in the address, where a redirect can carry it.
- Rejected: an editable hub address. It is a setting of the system's start; editing it on a page
  would add a write path for an address the simulator then posts to.

### 10. Each system describes its calls in an OpenAPI 3.1 document of its own

A system's module ships a hand-written `openapi.json` (OpenAPI 3.1.0, `info.title` its title):
its paths are the calls a program makes under its address, each with a summary and its answers;
the events it pushes are its `webhooks`. The control API serves it as
`GET /api/systems/<name>/openapi.json` (under `/api/`, so the read is never logged as a call to
the system nor faulted), and the API tab lists each call (method, path, what it does), a long
path shortened to its first three and last two segments, the events as "to the hub address",
with a link to download the document. An inner test reads each system's router and checks that
every route it answers is in its document and every operation in its document is a route it
answers; for ERP 1's one route for its iFlows, the calls are listed from the iFlows' allow-list
itself. So the document and the code cannot drift.

- Rejected: FastAPI's generated document. It would describe the routes' Python signatures (the
  iFlow route's catch-all path among them), not the calls as the real system takes them.

## Threats

- **A web page on another site drives the simulator through a developer's browser** (forged
  requests to `127.0.0.1:8131`): state-changing requests with a cross-site `Origin` are refused
  (403); proven by an inner test.
- **A web page uses DNS rebinding to reach `127.0.0.1` under its own name**: requests whose
  `Host` is not an allowed name are refused (400); proven by an inner test.
- **Someone on the network changes simulated data**: it listens on 127.0.0.1 by default; in a
  test environment it is reachable only on that environment's network. The data is made up and
  reset at will. No secret is held: the sign-ins it simulates accept made-up credentials.
- **It runs in production by mistake**: it refuses to start with `FCON_ENVIRONMENT=production`,
  and it is not in the product's image (ADR 0040); proven by a scenario.
- **Input**: every entry and setting is checked at the edge (a known kind and field, a number
  where a number is expected, a share from 1 to 100, an interval from 0.1 to 3600 seconds), and
  refused with what is wrong; the page escapes everything it prints (Jinja2 autoescape).
- **Exhausting memory or disk**: the call log keeps the last 200 calls per system, in memory and
  in the file; a system holds at most 10,000 entries of a kind, and automatic mode stops adding
  past it.
- **A request body large enough to fill the memory**: every request body, to a system or to the
  control plane, is capped at 1 MiB (`MAX_BODY_BYTES`; a posted document of 1,000 items is about
  200 KB). A larger `Content-Length` is refused with 413 before anything reads it, and a body
  streamed past the cap is cut and refused with 413 too; proven by inner tests.
- **The state file**: it holds made-up data only, never a secret of a real system; it is written
  with the user's default file permissions, and every value goes in as a bound parameter, never
  as SQL text.
- **The page's tab query leads elsewhere** (an open redirect): a redirect is built from the names
  of known systems and tabs only, never from a value the request sent; proven by an inner test.

## Risks / Trade-offs

- HTMX is a vendored script in a test tool, updated by hand; its version is in the file's name.
- The share of calls a scenario hits is random with a seed: a test that needs an exact count
  switches it on for every call.
- Undo: the simulator is a project of its own; removing `simulator/` and its CI job removes it.
  Nothing in the product changes.
- Known limits, left as they are (found by the independent review): the shown hub address drops
  an IPv6 address's brackets; switching the flaky master off and on again with no call between
  does not expire POS 1's tokens again.
