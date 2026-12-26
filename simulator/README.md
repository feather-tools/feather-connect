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
| `FCON_SIMULATOR_ERP_1_WEBHOOK_URL` | | The hub's webhook address ERP 1 pushes price changes to (`http` or `https` only, with a host, a port from 1 to 65535 if it names one, and no user name, password, space, control character or non-ASCII path, else it refuses to start, without showing the address). Unset: nothing is pushed, and each change is an event "not sent: no hub address". |
| `FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET` | | The key ERP 1 signs each push with (`X-Fcon-Signature: sha256=<hex HMAC-SHA256 of the body>`), the hub's webhook secret. Unset: pushes go unsigned. Never shown or logged. |

Each call a system answers is one line on stderr: `simulator <system> <METHOD> <path> <status> <ms>ms`.

**Kept across a restart.** Every change to a system (its entries and, for a system that serves
them, its deletions; what it was sent,
its mode and mix, its failure scenarios, whether its flaky calls are on, its last calls, and what
its module keeps of its own) is
written to the state file as it is made. Started again on the same file, each system takes up
what it held, and one left in automatic mode goes on; a system the file does not hold starts
from its starting set. Reset clears what the file holds of the system and writes its starting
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

**ERP 1**, at `/systems/erp-1/`, as the customer's the integration
layer puts it in front of the ERP (design: `openspec/changes/erp-simulator/`):

- `POST oauth/token`: OAuth 2.0 client credentials (any client id and secret, in basic auth) give
  a bearer token valid an hour; every other call answers 401 without one.
- `http/fcon/read/` and `http/fcon/write/`, the read and the write iFlow, before
  `API_PRODUCT_SRV/A_Product`, `API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity` and
  `API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord`:
  OData V2 JSON lists and single entities (`('<key>')`; each entity's `__metadata.uri` leads back
  to it, its key percent-encoded inside the quotes), with `$filter`, `$orderby`, `$top`,
  `$skip`, `$inlinecount`, `$select`, `$expand` and `$format=json`; any other option is refused
  (400). `$filter` is comparisons (`eq`, `gt`, `ge`, `lt`, `le`) joined by `and`, on the set's
  fields and `LastChangeDateTime`, with `'text'` (quotes doubled), a whole number, `datetimeoffset'<ISO>'` or
  `datetime'<ISO>'` (a date field compared by its day, the change time to the millisecond), so a
  program reads page by page after a key (`Product gt 'FG-1003'`); `$orderby` is a comma list of
  those fields (`LastChangeDateTime,Product`), ascending. Anything else, or any call while
  `allow-list-refused` is on, is the integration layer's plain-text 403.
- A product is served with its related records when `$expand` names them, built from its flat
  entry (issue 124): `to_Description` (English), `to_SalesDelivery` (one per sales area, with its
  sales status), `to_ProductSalesTax` (India, `JOIG`), `to_ProductUnitsOfMeasure` and, under it,
  `to_ProductUnitsOfMeasure/to_InternationalArticleNumber` (its barcode, marked main). The flat
  fields they come from (`GlobalTradeItemNumber`, `SalesAreas` as `1000/10, 2000/10:02`, a sales
  status after the colon, `TaxClassification`) are not served at the top level. A price has its
  `SalesOrganization` and `DistributionChannel`, and `Customer` (empty for the general price, a
  customer's number for that customer's own price, filterable), and `$expand=to_SlsPrcgConditionRecord` gives its
  condition record (rate and currency).
- A price's condition record, `A_SlsPrcgConditionRecord` (key `ConditionRecord`), has its
  `ConditionType`, `ConditionRateValue`, `ConditionCurrency` and `CreationDate` (the day the price
  was made), no change time; `$expand=to_SlsPrcgCndnRecdValidity` gives its validity (product,
  sales area, days). A filter may also ask SAP's day count, `NumberOfDaysSinceLastChange`: -1 for
  a price never changed since it was made, else the whole days in UTC from its last change to
  today (`NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange le 3`).
- `GET http/fcon/<iflow>/_info`, signed in, is the iFlow's description of itself:
  `{"version": "1.0.0", "entry_point", "allow_list"}`: exactly the calls the iFlow lets through,
  each `<METHOD> <path>`. The read list names the reads (products, prices, each service's
  `$metadata`, and the documents posted); the write list the same reads, its changes (PATCH of one
  entity by key) and its posts. `GET <service>/$metadata` of the products and prices services answers a small EDMX
  document naming their entity sets and each one's properties and navigations.
- Each answer's `X-Fcon-Source` header says who gave it: `cpi` for the integration layer's own
  (the sign-in, an allow-list refusal, a call not signed in, `_info`), `sap` for the ERP's, its
  refusals included.
- Changes: a `GET` with `X-CSRF-Token: Fetch` gets the sign-in's security token, with a session
  cookie (`SAP_SESSIONID_ERP1_100`) the ERP does not check; a `PATCH` of one
  product or price through the write iFlow sends it and `If-Match` with the version read (the
  `ETag`), and answers 204 with the new one (403 without the token, 428 without `If-Match`, 412
  when stale).
- Postings (design decision 10): a `POST` through the write iFlow, with the security token, of a
  sales order to `API_SALES_ORDER_SRV/A_SalesOrder` (items in `to_Item`) or of a goods movement
  to `API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader` (items in `to_MaterialDocumentItem`),
  as one deep insert: 201 with the document numbered (sales orders from 1000000001, material
  documents from 4900000001) and its items; a material it does not hold, or anything else it
  cannot take, 400 with nothing kept. A sales order item may carry its pricing conditions in
  `to_PricingElement` (`ConditionType`, `ConditionRateValue`, `ConditionCurrency`); a goods
  movement its `ReferenceDocument` (at most 16 characters). Read back with `$expand=to_Item`
  (`to_Item/to_PricingElement` for the items' prices too, or `to_MaterialDocumentItem`), and
  found by `$filter=PurchaseOrderByCustomer eq '...'` or `ReferenceDocument eq '...'` through
  either iFlow; a material document's key names its year and its number. The documents show as
  the tabs "Sales orders" and "Material documents", their items and the items' prices among what
  ERP 1 was sent.
- Its own scenarios: `allow-list-refused`, `stale-etag`, `csrf-fetch-failed`,
  `csrf-token-expired`, `csrf-token-expired-once` (the next posting's or change's token refused,
  then off), `answer-lost` (the next document posted is made, then answered 504 by the integration
  layer, then off), `old-iflow` (`_info` says version 0.9.0, where the iFlows are 1.1.0) and
  `erp-refuses-products` (a read of the products answered 403 by the ERP, "No authorization for
  API_PRODUCT_SRV"); the common call faults answer in the ERP's error object.
- Each call's `X-Fcon-Source` header is kept in its call log. Each price added or changed is
  pushed to `FCON_SIMULATOR_ERP_1_WEBHOOK_URL` in the background: one `POST` of the hub's event
  `{"id", "key", "time", "source": "erp-1", "type": "price.changed"}`, the key
  `<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`
  (`FG-1001|1000|10|PPR0|2026-01-01`), then `|Customer=<customer>` for a customer's price, `%`
  written `%25` and `|` `%7C` in every part, with `X-Fcon-Source: erp-1`, signed with
  `FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET` when it is set, a 5-second timeout and no retry;
  each push, and the hub's answer, is shown on its Sent tab, in the table "Events sent to the hub", and at
  `GET /api/systems/erp-1/events`. A deleted price pushes nothing.
- It starts with five products (FG-1001 to FG-1005, FG-1001 sold in the sales areas 1000/10 and
  2000/10) and eight prices, FG-1001's among them in 2000/10 and of the condition type ZPR1;
  automatic mode makes products sold in 1000/10, each with a valid barcode, and prices in 1000/10
  valid from the system's today up to 30 days ahead.

**POS 1**, at `/systems/pos-1/`, answering as POS 1's public API documents (each call
shape is an assumption the owner checks: `openspec/changes/pos-simulator/design.md`, Open
questions). Its one organization is `60001`; its refresh token is `1000.simulated-refresh-token`.

| Call | Does |
|---|---|
| `POST /oauth/v2/token` | A form: `grant_type=refresh_token`, `client_id`, `client_secret` (any), `refresh_token`. Answers `access_token`, `expires_in` 3600, `token_type` Bearer; another refresh token 400 `{"error": "invalid_code"}`. |
| `GET /api/v1/invoices` | `?organization_id=60001`, optional `last_modified_time` (ISO 8601), `page`, `per_page` (1 to 200, default 200): the invoices changed since that time, oldest change first, with `page_context.has_more_page`. No deletions are served. |
| `GET /api/v1/invoices/<invoice_id>` | `?organization_id=60001`: one invoice with its `line_items` (`item_id`, `sku`, `name`, `quantity`, `rate`, `item_total`); 404 code 1002 for an invoice it does not serve. |
| `POST /api/v1/items` | One item, JSON `name`, `sku`, `rate` (optional `description`, `unit`): 201 with the `item` and its new `item_id`. |
| `PUT /api/v1/items/<item_id>` | Changes an item's fields; a change of `rate` is also kept as a price. |

Every call under `/api/v1/` carries `Authorization: Zoho-oauthtoken <access_token>` and is answered
`{"code": 0, "message": "success", ...}`, or refused `{"code": <n>, "message": "..."}`: 401 code 57
for an access token it does not take, 400 code 6041 for another organization, 400 code 1001 for a
value it cannot use (`"rate is invalid"`, and not kept), 404 code 1002 for an unknown item or invoice. What it
was sent shows as "Sent to it: Items" and "Sent to it: Prices", one row per call. Access tokens live
in memory, the 1,000 newest, and a reset leaves them as they are.

Its own failure scenarios, and its answers to the common ones:

| Name | Label | While on |
|---|---|---|
| `access-tokens-expired` | Access tokens expired | at the first call after it is switched on, every access token given so far expires; a new one works (to expire again, switch it on again; saving every scenario with it left on expires nothing) |
| `refresh-refused` | Refresh token refused | the token address answers 400 `invalid_code`; calls with a current access token are still answered |
| `record-refused` | Record refused (validation) | an item call is refused, 400 code 1001 `name is invalid`, the item not kept |
| `day-limit-reached` | Daily limit reached | calls under `/api/v1/` answer 429 code 45, `Retry-After` the seconds to midnight UTC |
| `call-limit-reached` | Call limit reached | the POS's per-minute limit: 429 code 44, `Retry-After: 60` |
| `refused-call`, `failed-call` | | 403 code 9403, 500 code 9500 (codes of the simulator's own) |
| `sign-in-expired`, `sign-in-refused` | | 401 code 57 |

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
   (`making.today`, on its clock) and the keys each kind holds (`making.held["<kind>"]`): for
   dates near today, or an entry that names one held. Without a maker, each field makes its own
   value; a text key is `<kind>-<number>`, a whole-number key the next number after those the
   kind holds.
2. **Its starting set**: a JSON file in its module, `{"<kind>": [entry, ...]}`.
3. **Its routes**: `routes(state) -> APIRouter`, the calls a connector makes, written with FastAPI
   against its `SystemState`: `state.served(kind, changed_since=...)` (with the data faults applied),
   `state.served_one(kind, key)` (one entry read alone, the same faults but duplicates; `NotFound`
   while late rows hold it back), `state.deletions(kind, since)`, `state.add`, `state.change`, `state.delete`,
   `state.receive(kind, values)`, `state.entry(kind, key)`, and `state.hits("<scenario>")` for a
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
state, so a plug-in adds its listeners once per state (ERP 1 keeps a weak map).

**A plug-in's own parts.** `state.changed_at(kind, key)` is when an entry last changed, and
`state.revision(kind, key)` its revision, one more at each change and from 1 again after a reset
(a version or an ETag: two changes at the same clock time differ in revision). `state.times_switched_on(name)`
counts the times a failure scenario was switched on (each time it is set on alone; only from off to
on when every scenario is set at once, as the page's Save does; and when the flaky calls come back
on with it set): a plug-in that acts when a scenario is switched on compares it with the count it
saw last, as POS 1's `access-tokens-expired` does. `state.reset_listeners` are called after each reset, for what a plug-in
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
