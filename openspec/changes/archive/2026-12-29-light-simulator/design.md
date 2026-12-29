## Context

The simulator's `erp-1` and `pos-1` modules were shaped on one vendor's ERP and integration layer
and on one vendor's point of sale (about 4,000 lines). Their copies now live in
fcon-ready-made-integrations as the plug-ins `sap-s4-cpi-sim` and `zakya-1`. The agreed design
(issue 243, the owner, 29-Dec-2026) keeps the ids and makes both light and generic, with two
example templates on the built-in connectors. The simulator kit (state, modes, failure scenarios,
the control page) does not change.

```mermaid
flowchart LR
    subgraph sim["Simulator (development and tests only)"]
        erp["ERP 1<br/>materials, prices<br/>takes sales"]
        pos["POS 1<br/>takes items, prices<br/>bills with their lines"]
    end
    subgraph hub["Feather Connect"]
        t1["erp-materials-to-pos<br/>materials-feed, prices-feed"]
        t2["pos-sales-posting<br/>sales-posting"]
    end
    pg[("Postgres<br/>materials, prices,<br/>bills, price check")]
    duck[("DuckDB<br/>bills, sales report")]
    erp -- "JSON, OAuth2 client details" --> t1
    t1 -- "items, prices" --> pos
    t1 --> pg
    pos -- "JSON, OAuth2 refresh token" --> t2
    t2 -- "sales (a large one after approval)" --> erp
    t2 --> pg
    t2 --> duck
```

## Goals / Non-Goals

**Goals:** two small simulated systems that the product's scenarios and demos need, and two
templates that show one source sent to several destinations, an approval rule and a price check.

**Non-Goals:** any vendor's API shape; events pushed to the hub (no product scenario needs them
from these systems); a change to the simulator kit; the kit released as a library (#25).

## Decisions

### 1. The light systems replace the modules in place, under the same ids

`fcon_simulator.erp` and `fcon_simulator.pos` are rewritten; the vendor-shaped code is deleted.
*Rejected:* keeping the old modules beside new ones under new ids. They would keep vendor names in
the product, and their copies in the ready-made repository already carry other ids.

### 2. One plain JSON API shape for both systems

- A list: `GET /api/<kind>?changed_since=&page=&per_page=` answers
  `{"<kind>": [...], "has_more": true|false}`, oldest change first, then by key; `changed_since`
  goes by the kit's change time, so manual edits, automatic mode and the data faults apply.
- One alone: `GET /api/<kind>/<key>`; an unknown key is 404 `{"error": "..."}`.
- Writes: `PUT /api/<kind>/<key>` with the whole record: ERP 1's sales by bill number, POS 1's
  items and prices by SKU. A repeat replaces, so the HTTP connector's `SetById` fits.
- Errors are `{"error": "..."}` with the usual status (400, 401, 404, 422, 429, 500).

*Rejected:* `POST` with an idempotency key, which needs one more kind of state and shows nothing
the HTTP connector's scenarios don't already; offset or cursor paging, which the HTTP connector's
own scenarios cover against the suite's fake server.

### 3. One token desk for both systems, in the simulator package but not in the kit

A small module `fcon_simulator.tokens` answers `POST <system>/oauth/token` for one grant, gives
random bearer tokens lasting an hour, keeps them with the system's state across a restart, and
applies two failure scenarios, refresh refused and tokens expired, the second from POS 1's old
module. ERP 1 takes `client_credentials` (client id and secret in a basic header or the form, any
values accepted); POS 1 takes `refresh_token`, with one made-up refresh token. Errors are
RFC 6749's (`invalid_grant`, `invalid_client`, `unsupported_grant_type`).

*Rejected:* a copy per system (two of the same thing to keep); putting it in the kit's public
names, which the ready-made repository imports, so it would become a kit change.

### 4. A bill is served with its lines

POS 1 keeps bills and bill lines as two kinds, each added with the ordinary add form (the agreed
design), and serves a bill with its lines inside it. A line added, changed or deleted counts as a
change of its bill for `changed_since`.
*Rejected:* serving the lines as a list of their own. The sales template would then read two
datasets and join them before posting, and could post a bill whose lines it had not read yet.

### 5. In each database, a bill is one row with its lines kept as JSON

The template writes each bill as one row (its number, time, total, and its lines as JSON), in
Postgres and in DuckDB, and the template's SQL gives the lines as a view. One dataset, one
operation per destination, and a bill and its lines never disagree.
*Rejected:* a route writing two tables per bill; a route turns one change into one record.

### 6. The price check is a query the developer runs, not a view

It joins the sales template's bill lines with the materials template's prices, in the same
Postgres database. A view would fail to create unless the other template's table exists first.
The query is a file of the sales template (`sql/price_check.sql`), and its README says it needs the
materials template's prices in the same database and compares with the price now.
*Rejected:* a view made by either template; one SQL file shared by both, which ties two copies a
developer owns separately.

## Risks / Trade-offs

- [A bug in the light systems hides behind the scenarios that use them] → each has its own spec
  and unit tests, and the HTTP connector's own scenarios stay on the suite's fake server.
- [Scenarios of #207, built at the same time, may use the old shapes] → `origin/main` is merged
  before the push; the PR lists what the light systems keep.
- [The vendor-shaped behaviour no longer tested here] → tested in the ready-made repository.

## Threats

The simulator never runs in production (it refuses to start with production settings), so these
are kept small:

- Tokens are random (`secrets`), never from the seeded random numbers, never logged; the call
  log keeps no header or body. At most 1,000 kept per system, the oldest dropped.
- Any client id and secret are accepted by ERP 1, and POS 1's refresh token is a made-up value in
  the code: both say so in their descriptions.
- What a program sends is checked before it is kept: a JSON object, known fields, a decimal amount;
  a sale naming an unknown material is refused whole.

## Migration Plan

Nothing deployed changes. The removed code lives on in the ready-made repository, and a revert of
this PR brings it back here.
