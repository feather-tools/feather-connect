# Feather Connect simulator

An app apart from the product that stands in for outside systems while flows and connectors are
developed, tested and shown (R13.21, issue 131, ADR 0040). Each **simulated system** answers a
program at its own address the way the real system does, so a connector pointed at it needs no
change. One control page, and the same controls through a JSON API for tests, show and steer every
system: its mode, its failure scenarios, what it holds, what it was sent, the calls it answered,
the events it sent and the calls a program can make to it.

It never runs in production: it refuses to start when `FCON_ENVIRONMENT` is `production`.

This folder is a uv project of its own, with its own lock file, holding one package,
`fcon-simulator`: the app, its kit, and every simulated system as a module of it (R13.21). Nothing
here changes the product's packages, lock file, image or checks.

## Running it

```sh
uv run --project simulator fcon-simulator
```

Then open <http://127.0.0.1:8131/>. For a quick look that keeps nothing, from `simulator/`:

```sh
FCON_ENVIRONMENT=development FCON_SIMULATOR_SYSTEMS=erp-1,pos-1 FCON_SIMULATOR_DATABASE=:memory: uv run fcon-simulator
```
 Settings, all optional, from environment variables:

| Setting | Default | What it does |
|---|---|---|
| `FCON_SIMULATOR_HOST` | `127.0.0.1` | Where it listens. `0.0.0.0` only inside a test environment's network. |
| `FCON_SIMULATOR_PORT` | `8131` | Its port. |
| `FCON_SIMULATOR_SYSTEMS` | every installed system | A comma list of the systems to run, by name (`erp-1`, `pos-1`). |
| `FCON_SIMULATOR_SEED` | `131` | The seed a reset starts the random numbers from, so a run repeats. |
| `FCON_SIMULATOR_ALLOWED_HOSTS` | | A comma list of host names it answers at besides `127.0.0.1`, `localhost`, `[::1]` and `FCON_SIMULATOR_HOST` (`simulator` in a test environment). A request to any other host name is refused (400), so a web page cannot reach it through a name that resolves to this machine. |
| `FCON_SIMULATOR_DATABASE` | `fcon-simulator.sqlite3` | The SQLite file each system's state is kept in, in the folder it starts in unless a path is given. `:memory:` keeps nothing. |
| `FCON_ENVIRONMENT` | | `production` refuses to start. |

Each call a system answers is one line on stderr: `simulator <system> <METHOD> <path> <status> <ms>ms`.

**Kept across a restart.** Every change to a system (its entries and, for a system that serves
them, its deletions; what it was sent,
its mode and mix, its failure scenarios, whether its flaky calls are on, its last calls, and what
its module keeps of its own) is
written to the state file as it is made. Started again on the same file, each system takes up
what it held, and one left in automatic mode goes on; a system the file does not hold starts
from its starting set, and so does one whose saved data no longer fits it (written by an older
version of the simulator: an entry of a shape it no longer takes, or of a kind it no longer
serves), saying so once in the log; the other systems keep theirs. Reset clears what the file holds of the system and writes its starting
set. The random numbers are not kept: after a restart they start again from the seed. The file
is for one simulator at a time: a second one started on it is refused, saying the file is in
use. Delete the file to start every system afresh. A file written before the flaky switch
(schema 2) is taken up as it is, its systems' flaky calls on; a file of any other version is
refused, saying to delete it.

In a test environment, `compose.yaml` runs it as a service (`docker compose -f simulator/compose.yaml
up --build`, or `include:` it from the environment's own compose file); a connection's base address
then points at `http://simulator:8131/systems/<name>`.

## The systems

| Name | Title | Package | What a connector calls |
|---|---|---|---|
| `erp-1` | ERP 1 | `fcon_simulator.erp` (issue 132) | Below. |
| `pos-1` | POS 1 | `fcon_simulator.pos` (issue 133) | Below. |

Both answer in the same plain JSON (design: `openspec/changes/light-simulator/`). Every call under
`/api/` carries `Authorization: Bearer <access token>`, got from `POST /oauth/token` and valid an
hour; without a current one it answers 401. Errors are `{"error": "<what is wrong>"}` with their
status (400, 401, 404, 422; the common failure scenarios' 403, 429 with `Retry-After: 60`, 500
and 401 too). Money is text with two places (`"120.00"`) in rupees (`INR`); times are ISO 8601
in UTC. A list, `GET /api/<kind>?changed_since=&page=&per_page=` (`page` from 1, `per_page` 1 to
200, default 100), answers `{"<kind>": [...], "has_more": true|false}`, oldest change first, then
by key, each record with its `changed_at`; a query value it cannot use is 400. Access tokens are
random, the 1,000 newest kept with the system's state, so they last across a restart and a reset.

**ERP 1**, at `/systems/erp-1/`:

| Call | Does |
|---|---|
| `POST /oauth/token` | A form, `grant_type=client_credentials`, the client id and secret in a Basic header or as `client_id` and `client_secret` (any non-empty values; none kept). 400 `unsupported_grant_type`, 401 `invalid_client`. |
| `GET /api/materials`, `GET /api/prices` | The materials (`material`, `name`, `unit`) and their prices (`material`, `amount`, `currency`), one current price per material, changed since a time, a page at a time. |
| `GET /api/materials/<material>`, `GET /api/prices/<material>` | One alone, or 404. |
| `PUT /api/sales/<bill>` | A sale with its lines: `{"bill", "sold_at", "currency", "total", "lines": [{"line", "material", "quantity", "price", "amount"}]}`. Kept by bill with its lines (posting it again replaces the sale and its lines whole, a line it no longer has forgotten) and answered `{"sale": ...}`; refused whole, 422, when a line names a material ERP 1 does not hold (`ERP 1 holds no material "TEA-999".`), two lines share a line number, or it cannot be taken. Shown as "Sales", with the count of its lines, and its lines as "Sale lines", keyed `<bill>-<line>` (`B-0001-1`). |

It starts with five materials and their prices: FG-1001 Espresso machine 349.00, FG-1002 Coffee
grinder 129.00, FG-1003 Milk frother 59.00, TEA-001 Masala tea 120.00, TEA-002 Ginger tea 110.00.
Automatic mode numbers new materials after the FG- ones held and prices materials held. Its own
failure scenario: `access-tokens-expired`.

**POS 1**, at `/systems/pos-1/`:

| Call | Does |
|---|---|
| `POST /oauth/token` | A form, `grant_type=refresh_token&refresh_token=pos-1-refresh-token` (made up; `pos-1-refresh-token-2` is taken too, for a connection's other side; a client id and secret may be sent, any taken). 400 `invalid_grant` for another refresh token, `unsupported_grant_type` for another grant. |
| `GET /api/bills` | The bills changed since a time, a page at a time, each `{"bill", "sold_at", "currency", "total", "changed_at", "lines": [{"line", "material", "name", "quantity", "price", "amount"}]}`. A line's amount is its quantity times its price; the total is the sum of the lines. A bill counts as changed when one of its lines is added, changed or deleted. A bill without lines is not rung up yet and is left out. |
| `GET /api/bills/<bill>` | One bill with its lines, or 404, as for a bill it does not hold, when the bill has no lines. |
| `PUT /api/items/<material>`, `PUT /api/prices/<material>` | An item (`name`, `unit`) or a price (`amount`, `currency`), kept by material number (sending it again replaces it), answered `{"item": ...}` or `{"price": ...}`; 422 for a value it cannot keep. |

Bills and bill lines (key `line_id`, such as `B-0001-1`, naming their bill) are two kinds, each
added with the page's ordinary form. It starts with bills B-0001 (2 TEA-001 at 120.00 and 1
FG-1002 at 129.00: 369.00) to B-0005, and has been sent no item or price. Automatic mode makes
bills, sold today, and lines of the bills held; a new bill is numbered past every bill number a bill
or a line names, so it never takes the lines a deleted bill left.

Its own failure scenarios:

| Name | Label | While on |
|---|---|---|
| `access-tokens-expired` | Access tokens expired | at the first call after it is switched on, every access token given so far is turned away; a new one works (to expire again, switch it on again; saving every scenario with it left on expires nothing) |
| `refresh-refused` | Refresh token refused | the token address answers 400 `invalid_grant`; calls with a current access token are still answered |

## What it serves

| Address | What |
|---|---|
| `/systems/<name>/...` | Each simulated system's own API: what a connector calls. |
| `/` | The control page: every system side by side (below). |
| `/api/systems/...` | The control API, the page's controls for tests (below). |
| `/readyz`, `/healthz` | Ready and running checks. |

The control API, under `/api/systems`:

| Call | Does |
|---|---|
| `GET /api/systems` | The running systems: name, title, address, mode. |
| `GET /api/systems/<name>` | One system's whole state: mode and mix, scenarios, entries, what it was sent, calls. |
| `PUT .../<name>/mode` | `{"mode": "automatic", "interval_seconds": 1, "adds": 2, "changes": 0, "deletes": 0}` or `{"mode": "manual"}`. |
| `POST .../<name>/automatic/rounds` | `{"rounds": 3}`: that many rounds of automatic changes now, whatever the mode. |
| `PUT .../<name>/scenarios/<scenario>` | `{"on": true, "share": 100}`: a failure scenario on or off, for a share (1 to 100 per cent) of calls. |
| `PUT .../<name>/scenarios` | `{"on": true}`, `{"share": 25}` or both: every failure scenario of the system at once. |
| `PUT .../<name>/flaky` | `{"on": false}`: its flaky calls off (no failure scenario applies, each keeping its setting) or back on. |
| `GET .../<name>/openapi.json` | Its description of the calls a program can make (OpenAPI 3.1); 404 for a system that has none. |
| `POST .../<name>/entries/<kind>` | Add an entry (201; 409 when its key is taken). |
| `PUT .../<name>/entries/<kind>/<key>` | Change an entry's fields (404 when it is not there). |
| `DELETE .../<name>/entries/<kind>/<key>` | Delete an entry (204). |
| `GET .../<name>/received/<kind>` | What programs sent it, of one kind. |
| `GET .../<name>/calls` | The calls it answered, newest first (the last 200), with the request headers its system names (`headers`). |
| `GET .../<name>/events` | The events it sent (a webhook's pushes), newest first (the last 200): when, the event, the entry's key and the receiver's answer. |
| `POST .../<name>/reset` | `{}` or `{"seed": 7}`: back to the starting set, manual mode, every scenario off, flaky calls on. |

A key that holds a slash is sent as `%2F` (`.../entries/items/K%2F1`). A value that cannot be used
answers 422 with `{"detail": "<what is wrong>"}`. A change whose `Origin` header names another site
is refused (403).

### The control page

A strip at the top has a chip per system (`ERP 1 · Manual · Flaky off`), a link to its card. Each
system has a card: its title, a pill for its mode and one for its flaky calls (`Flaky: 2 on`), its
address, a switch between manual and automatic mode (in automatic mode, the mix's fields and
Set), and Reset. Below them, tabs: one per kind of entry it serves and per kind it is sent, then
**Received** (the calls it answered), **Sent** (the events it pushed, and the hub's address; "sends
no events" for a system that pushes none), **Flaky** (the flaky switch, All on, All off, a share
for all, and each scenario's switch and share, saved together) and **API** (the calls in its
`openapi.json`, with a link to download it). The tab shown is kept in the address, one query
parameter per system: `/?erp-1=prices&pos-1=flaky` (the first tab needs none), so a form's answer
and Reload keep it. The tab shown refreshes itself every 2 seconds. Every switch is a button or
checkbox in a form, so the page works without JavaScript.

### Modes

- **Manual**: entries change only when a person or a test changes them.
- **Automatic**: every `interval_seconds`, a round adds, changes and deletes entries of each kind
  the system serves, in the mix set. The changes are drawn from the system's seeded random
  numbers, so after a reset with the same seed the same rounds make the same changes.

### Failure scenarios

Every system has the common ones; a system may add its own. Each is on or off, for every call or a
share of them (drawn from the seed). A system's **flaky calls** switch them all off at once, each
keeping its setting, and back on (on at the start and after a reset).

| Name | Label | While on |
|---|---|---|
| `refused-call` | Refused call | 403 |
| `failed-call` | Failed call | 500 |
| `slow-call` | Slow call | answered after 5 seconds |
| `dropped-call` | Dropped call | the connection is closed partway through the answer |
| `call-limit-reached` | Call limit reached | 429 with `Retry-After: 60` |
| `sign-in-expired` | Sign-in expired | 401, the sign-in has expired |
| `sign-in-refused` | Sign-in refused | 401, the sign-in was refused |
| `duplicates` | Duplicated entries | each entry served twice in a list (a read of one entry gets it once) |
| `late-rows` | Late rows | an entry changed in the last 30 seconds is held back, then served with its earlier change time; a read of it alone does not find it meanwhile |
| `deleted-for-good` | Rows deleted for good | a read of changes gets no deletions |
| `keys-rewritten` | Keys rewritten | an automatic change gives an entry a new key |
| `field-added` | Field added | each entry served carries one more field |
| `field-removed` | Field removed | each entry served lacks its last field but the key |
| `burst-of-events` | Burst of events | each automatic round makes 50 changes |

## Writing a simulated system

A simulated system is a module of `fcon-simulator`, `fcon_simulator.<system>` (R13.21: one
package, every simulated system a module of it), listed by one entry point in the package's
`pyproject.toml`: the app finds it there, and neither the app nor the other systems change.
Everything it needs comes from one import, `fcon_simulator.kit`. POS 1
(`packages/fcon-simulator/src/fcon_simulator/pos/`) is a complete example.

A simulated system's module writes:

1. **Its kinds of entry**: an `EntryKind` per kind it serves or receives (each name its own, and
   none of `received`, `sent`, `flaky` or `api`: each names a tab of the page), with its key and its
   `Field`s (`text`, `integer`, `decimal` with its `places`, or `date` in ISO 8601), and optionally
   a `maker(rng, number)` that makes a new entry for automatic mode from the seeded random numbers.
   A `seeing_maker(rng, number, making)`, declared in its place, also sees the system's today
   (`making.today`, on its clock), the keys each kind holds (`making.held["<kind>"]`) and its
   entries (`making.entries["<kind>"]`): for dates near today, or an entry that names one held. Without a maker, each field makes its own
   value; a text key is `<kind>-<number>`, a whole-number key the next number after those the
   kind holds.
2. **Its starting set**: a JSON file in its module, `{"<kind>": [entry, ...]}`.
3. **Its routes**: `routes(state) -> APIRouter`, the calls a connector makes, written with FastAPI
   against its `SystemState`: `state.served(kind, changed_since=...)` (with the data faults applied),
   `state.served_one(kind, key)` (one entry read alone, the same faults but duplicates; `NotFound`
   while late rows hold it back), `state.deletions(kind, since)`, `state.add`, `state.change`, `state.delete`,
   `state.receive(kind, values)`, `state.forget_received(kind, key)`, `state.entry(kind, key)`, and `state.hits("<scenario>")` for a
   scenario its routes apply themselves. `json_object(request)` and `parse_time(text)` check what a
   program sends; raising `Refusal` answers 422 (`NotFound` 404, `AlreadyThere` 409). A route may
   be `async def` or plain `def` (FastAPI runs those on a thread pool): every read and change of
   the state holds its lock, and a step of several reads and changes may hold `state.lock` too.
   A step of several changes that must be kept whole (a document and its items) holds
   `state.changes()` instead: the lock and one transaction of the state file, taken in that order
   (never take `state.lock` inside it), so a simulator that stops half way keeps none of it. It
   undoes only the file, never what the state holds in memory, so make every check
   (a material that exists, room for the items) before entering it.
4. **Its own failure scenarios** (optional): `Scenario(name, label, answer)`. With an `answer`, every
   call is answered with it while the scenario is on; without one, its routes ask
   `state.hits(name)` and act (a stale ETag on a conditional write, say).
5. **Its own answer to a common scenario** (optional): `answers={"call-limit-reached": json_answer(...)}`
   or any function returning a Starlette `Response`, in its system's error format.
6. **Its description of its calls**: `openapi.json` in its module (OpenAPI 3.1.0, `info.title`
   its title, each call with a `summary` and its `responses`, the events it pushes as `webhooks`),
   given as `api_description`. The page's API tab lists it and the control API serves it;
   `tests/test_openapi.py` checks, for each system it names, that every route is described and
   every described call is a route, so add a new system there.
7. **Whether it serves deletions**: `SimulatedSystem(serves_deletions=True)` when its reads of
   changes report the entries deleted (`state.deletions`). Off by default, as for ERP 1 and POS 1:
   its state then keeps no deleted entry, in memory or in the state file (and drops those an older
   file holds). On, it keeps the newest 10,000 of each kind and forgets the oldest past that.
8. **A function returning its `SimulatedSystem`**, and the entry point to it:

```toml
# packages/fcon-simulator/pyproject.toml
[project.entry-points."fcon_simulator.systems"]
erp-1 = "fcon_simulator.erp:system"
example = "fcon_simulator.example:system"
```

```python
"""A made-up ERP's products and prices, as a connector sees them."""

from importlib.resources import files

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fcon_simulator.kit import (
    Entry,
    EntryKind,
    Field,
    Scenario,
    SimulatedSystem,
    SystemState,
    json_answer,
    json_object,
)

PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="product",
    fields=(
        Field("product", "Product"),
        Field("amount", "Amount", kind="decimal"),
        Field("valid_from", "Valid from", kind="date"),
    ),
)
STALE_VERSION = Scenario("stale-version", "Stale version")  # applied by the routes below


def routes(state: SystemState) -> APIRouter:
    router = APIRouter()

    @router.get("/prices")
    async def read_prices() -> dict[str, list[Entry]]:
        return {"prices": state.served("prices")}

    @router.put("/prices/{product}")
    async def write_price(product: str, request: Request) -> JSONResponse:
        if state.hits(STALE_VERSION.name):  # answered the way the real system answers it
            return JSONResponse({"error": "The version is stale."}, status_code=412)
        return JSONResponse(state.change("prices", product, await json_object(request)))

    return router


def system() -> SimulatedSystem:
    return SimulatedSystem(
        name="example",
        title="Example ERP",
        serves=(PRICES,),
        routes=routes,
        starting_set=files(__package__) / "starting_set.json",
        api_description=files(__package__) / "openapi.json",
        scenarios=(STALE_VERSION,),
        answers={"call-limit-reached": json_answer(429, "Rate limit exceeded.", {"Retry-After": "60"})},
    )
```

Then `uv sync` from `simulator/`, and the system runs with the others.

**What a module keeps of its own** (its sign-ins, say) goes through `state.keep(name, key, value)`,
`state.kept(name)` and `state.forget(name, key)`: kept in the state file with the rest, taken up
after a restart, and forgotten at a reset.

**Request headers in the call log.** `SimulatedSystem(call_headers=("X-Fcon-Source",))` names
request headers whose values each call keeps (cut to 200 characters; empty when not sent), shown
as a column each in the table "Calls received, newest first" (the Received tab) and as `headers`
in the control API's calls.

**Events.** A system that pushes events when an entry changes (a webhook on a price change)
appends a listener to `state.change_listeners`: it is called with each `Change` (kind, key, added,
changed or deleted, the entry, the change time kept with it) to an entry the system serves. A
listener's error is logged in one line (logger `fcon_simulator.state`) and does not undo the
change: the change stays made, the other listeners are still told, and an automatic round goes
on. A listener is called while the state's lock is held, so it hears the changes in the order
made and sends nothing itself: it hands the sending to `state.in_background(job)`, which runs
jobs one at a time, in order, on the system's own thread (False, and the job never runs, when
1,000 already wait; a job's error is logged and the next runs; jobs not started are dropped at
reset, and an event the job running at a reset logs is not kept). Each push is recorded with
`state.log_event(Event(at, event, key, answer))`; with `SimulatedSystem(sends_events=True)` the
page shows them on its Sent tab, in the table "Events sent to the hub" (with
`hub_address` beside it), and `state.events()` and the control API give the
last 200, newest first, cleared by reset. `routes(state)` runs each time an app is built on the
state, so a plug-in adds its listeners once per state (POS 1's bills keep a weak map).

**A plug-in's own parts.** `state.changed_at(kind, key)` is when an entry last changed, and
`state.revision(kind, key)` its revision, one more at each change and from 1 again after a reset
(a version or an ETag: two changes at the same clock time differ in revision). `state.times_switched_on(name)`
counts the times a failure scenario was switched on (each time it is set on alone; only from off to
on when every scenario is set at once, as the page's Save does; and when the flaky calls come back
on with it set): a plug-in that acts when a scenario is switched on compares it with the count it
saw last, as the light systems' `access-tokens-expired` does. `state.reset_listeners` are called after each reset, for what a plug-in
keeps of its own (sign-ins, say). A plug-in's own setting is read in its system function from the
environment; one it cannot use raises `SettingsError(what, todo)` (in the kit), and the command
prints it and refuses to start.

**A connector's own tests** use the same code: `system().app()` is the system alone as an ASGI
app, with its call faults and call log and without the control page, to mount in process (for
example with FastAPI's `TestClient`). Its state is the `SystemState` given to `app(state)`, so a
test switches a scenario on with `state.set_scenario(name, Setting(on=True))` (`Setting` is in
the kit too).

## Checks

From `simulator/`, the same checks as the product's:

```sh
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run vulture
uv run --directory packages/fcon-simulator deptry .
uv run pytest            # 100% line and branch coverage of fcon_simulator, its systems included
```

The acceptance scenarios (`openspec/changes/simulator-app/specs/simulator/spec.md`,
`openspec/changes/erp-simulator/specs/erp-simulator/spec.md` and
`openspec/changes/pos-simulator/specs/pos-simulator/spec.md`) start the command for each
scenario: from the repo root,
`ACCEPTANCE_PRODUCT=off uv run --project acceptance-tests python acceptance-tests/run_acceptance.py -i simulator-app`
(or `-i erp-simulator` for ERP 1's, `-i pos-simulator` for POS 1's). The scenarios that open the
control page need a browser (Chromium, through Playwright); without one they stop with an error.
