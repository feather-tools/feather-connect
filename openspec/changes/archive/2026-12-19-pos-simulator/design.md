## Context

Issue 133 (rating yellow, M1.1, blocked by #131) asks for a simulated Zakya POS, a module of the
simulator app built in #131 (ADR 0040; R13.21, owner, 18-Dec-2026: every simulated system is a
module of `fcon-simulator`). The user said of these simulators "do what is best,
autopilot" (17-Dec-2026), so each point below is settled with the simplest option that fits, and
the issue's agreed-design checklist repeats them for the owner to confirm.

Issues #123, #125 and #88 could not be read while this was written. The shapes of Zakya's calls
therefore follow Zakya's public API documentation (it follows Zoho's API style) as closely as is
simple; each is an assumption, B1 to B6, listed under Open questions for the owner to check
against #123 point 7 and #88.

**Renamed at the user's request** (18-Dec-2026: no vendor names in the simulator). The system,
its module and this change were first named after the Zakya POS it imitates; they are now POS 1
(`pos-1`, `fcon_simulator.pos`) and the change `pos-simulator`, its spec `specs/pos-simulator`.
The call shapes stay as Zakya's documentation gives them, since a connector calls those; the
planning text still says what POS 1 imitates.

This branch does not change `fcon-simulator` (the app and its kit): #132's branch changes the kit
at the same time. Everything POS 1 needs that the kit lacks is built inside this module
(decision 3 is the one case).

```mermaid
flowchart LR
    connector["Connector under test<br/>(#125, or its own tests)"] -- "token, items, invoices" --> pos
    test["Acceptance test"] --> api["Control API<br/>/api/systems/pos-1/…"]
    person["Tester (browser)"] --> page["Control page<br/>POS 1 beside ERP 1"]
    subgraph sim["fcon-simulator (one process)"]
        pos["POS 1's routes<br/>/systems/pos-1/…"] --> tokens[("Access tokens<br/>kept with its state")]
        pos --> state[("POS 1's state: invoices,<br/>items and prices sent, calls")]
        api --> state
        page --> state
    end
```

## Goals / Non-Goals

**Goals:** Zakya POS's own calls (refresh-token sign-in, items and prices received, invoices
served changed since a time and page by page), its starting set and invoice maker, its own failure
scenarios (access tokens expired, refresh token refused, record refused, daily limit), and every
common failure scenario answered in Zakya's error format. Added on the user's ask (18-Dec-2026),
so the hub can post a POS sale into ERP 1: one invoice read alone, with its line items
(decision 8).

**Non-Goals:** the end-to-end run of #125 against it (no #125 code yet; it runs when #125 lands);
price books; the authorization-code grant; webhooks from Zakya; any change to the kit.

## Decisions

### 1. Zakya's call shapes, as its public documentation gives them (B1)

The system is `pos-1`, titled "POS 1", at `/systems/pos-1`; it imitates Zakya POS. Its calls are under `/api/v1`, and
each names the organization in `?organization_id=`; the starting set has one, `60001`. An answer
is `{"code": 0, "message": "success", ...}`; a refusal is `{"code": <n>, "message": "..."}` with
an HTTP status: 400 for a value that can't be used, 401 for a token, 404 for an unknown item, 429
for a limit. A missing or unknown organization is 400, code 6041, "This organization does not
exist." A body or query Zakya can't read is answered the same way (400, code 1001, "<field> is
invalid"), never with the kit's own 422.

Every common call fault of #131 is answered in that format, through the kit's `answers`: refused
call 403, failed call 500, sign-in expired and sign-in refused 401 code 57 ("You are not
authorized to perform this operation."), call limit 429 (decision 7). Zakya's public
documentation names no code for a refused or a failed call, so each gets a non-zero code of its
own and a message; the spec's "A failed call is told in Zakya's words" checks the format (a code
other than 0 and a message, no `detail`), not the number, which the owner checks (open question
1).

- Rejected: a simpler format of our own. The connector must reach the simulator exactly as it
  reaches Zakya (R13.21), so the format is the point.

### 2. Sign-in: a refresh token traded for access tokens kept with its state (B2)

`POST /systems/pos-1/oauth/v2/token`, a form with `grant_type=refresh_token`, `client_id`,
`client_secret` and `refresh_token`, answers `access_token`, `expires_in` 3600 and `token_type`
`Bearer`. Any client id and secret are accepted; the refresh token must be the one the system
starts with, `1000.simulated-refresh-token`. Any other answers 400 `{"error": "invalid_code"}`, as
Zoho's accounts server does; so does the starting one while the scenario `refresh-refused`
("Refresh token refused") hits, which the token route applies itself, so it touches no other
call. Calls carry `Authorization: Zoho-oauthtoken <access_token>`; none, an unknown one or one
past its time answers 401 code 57. The spec shows the hour as the `expires_in` a program is
told; the refusal after 3600 seconds is proven by an inner test on the kit's clock, as no
acceptance scenario waits an hour.

Each refresh makes a new access token, kept with its expiry: a dictionary from token to expiry,
the 1,000 newest kept, each also kept in the simulator's state file through `state.keep` as
"access-tokens", so they are there after a restart. A reset forgets what the state keeps, so a
reset listener keeps them again. Tokens are random text from `secrets`,
not from the system's seeded random numbers, so the number of refreshes never changes the
automatic changes a seed makes (R13.9). A reset keeps the access tokens, by choice: a program
signed in keeps working after a test resets the data, as a hub stays signed in to Zakya whatever
happens to its records, so a test that resets between two runs of a flow does not also test the
sign-in. A test that wants the tokens gone switches `access-tokens-expired` on (decision 3).

- Rejected: forgetting the tokens at each reset, through the kit's `reset_listeners` (as the SAP
  system forgets its sign-ins). Every test that resets would then also make the hub sign in
  again, and a failure there would hide what the test was about; expiring them is one switch.
- Rejected: one fixed access token. A refresh could not be told from no refresh, and no token
  could expire on its own.
- Rejected: signed tokens (JWT). They need a key and check nothing a dictionary doesn't.

### 3. Making the access tokens expire now: a scenario of POS 1's own

The scenario `access-tokens-expired` ("Access tokens expired") is applied by POS 1's routes. It
takes effect at the next POS 1 call after it is switched on (the kit has a hook for a reset, but
none for a scenario switched on): that call notes the switch and makes every access token given
so far expire; a token given after that works. To expire tokens again, a test switches it off and
on. Its share of calls does not apply. The scenario's text in the code says so.

- Rejected: giving this meaning to the common `sign-in-expired`. The kit answers a common
  scenario before a system's routes run, for every call including the token address, so while it
  is on a refresh cannot bring the program back, and the token is no worse after it is off. It
  stays as the plain call fault: each call it hits is answered as an expired token.
- Rejected: a control API call to expire tokens. The kit offers a plug-in no control-API action
  of its own; it is a candidate for the kit later (an open question).
- Rejected: a short token life set at start. Every test would wait for real time to pass.

### 4. A refused record: one call per item, refused alone (B4)

Zakya takes one item per call, so a refused record is one call's 400, and the other items of the
same delivery, being calls of their own, are kept. `POST /api/v1/items` (`name`, `sku`, `rate`,
optional `description` and `unit`) answers 201 with the `item` and a new `item_id`;
`PUT /api/v1/items/{item_id}` changes one (404 code 1002 for an unknown item). An item without a
name or a SKU, with a negative rate or one of more than two decimal places, or with a SKU another
item has, is always refused: 400 code 1001, "<field> is invalid" or "An item with this SKU already
exists." While the scenario `record-refused` ("Record refused (validation)") is on, its share of
item calls is refused the same way, naming `name`. A refused item is not kept.

- Rejected: a batch call answering each record's result. Zakya's items API takes one item a call
  (B4); a batch would be a shape the connector never meets.

### 5. Items and prices received, no price books (B3)

Two received kinds: `items` (`item_id`, `name`, `sku`, `rate`, `description`, `unit`), one entry
each time an item is created or changed, and `prices` (`item_id`, `sku`, `rate`), one entry each
time a change carries a `rate`. They show as "Sent to it: Items" and "Sent to it: Prices" in
POS 1's section, beside ERP 1's products and prices.

- Rejected: price books (`/api/v1/pricebooks`). The hub's price is an item's selling rate in what
  is known of #125; a price book is a second kind with its own items list, added when #123 point 7
  asks for it.

### 6. Invoices served changed since a time, by page number (B5)

The served kind `invoices`, keyed by `invoice_id` (whole numbers served as text, as Zakya serves
ids), with `invoice_number`, `date`, `customer_name`, `total`, `currency_code` (INR), `status` and
`last_modified_time`. The starting set has 5; the maker makes new ones with made-up customers and
totals from the seed. `last_modified_time` is the time the simulator last changed the invoice, the
kit's change time (`state.changed_at`, read under the state's lock with the invoices), not a field
a person edits: the same time the read since a time goes by, and after a reset the reset's time
for the starting invoices. It is served as ISO 8601 with a colon in the offset
(`2027-01-04T09:30:00+00:00`); Zoho serves `2027-01-10T13:03:20+0000` (open question 8).

`GET /api/v1/invoices?last_modified_time=<ISO>&page=<n>&per_page=<n>` serves the invoices changed
since that time, oldest change first then by id, `per_page` from 1 to 200 (default 200), with
`page_context` (`page`, `per_page`, `has_more_page`). The kit's data faults apply. A deleted
invoice is simply no longer served: Zakya serves no deletions, so a program reading the invoices
changed since a time never learns that one was deleted, and the routes do not use the kit's
`state.deletions`. The spec says so in its Purpose.

- Rejected: serving deletions (a list of deleted invoice ids beside the changed ones). The
  connector would meet a shape Zakya never sends; when #125 needs to learn of a deleted or voided
  invoice, Zakya's way is the invoice's `status` (void), which the simulator already serves.

- Rejected: a cursor of our own. Zakya pages by number; a list that changes between two pages may
  skip or repeat an invoice, as Zakya's does, which is worth a connector meeting.

### 7. Call limits: the common one per minute, a daily one of POS 1's own (B6)

The common `call-limit-reached` is Zakya's per-minute limit: 429, `Retry-After: 60`, code 44,
"You have made too many requests per minute." The scenario `day-limit-reached` ("Daily limit
reached") is answered 429, `Retry-After` the seconds until midnight UTC, code 45, "You have
reached the daily limit of API calls."

The spec holds a scenario for the daily limit only: the per-minute limit is the common
scenario, whose "Too many calls" scenario in the simulator-app spec already proves a 429 with when
to try again; Zakya's code 44 and its message are proven by an inner test.

- Rejected: a separate `minute-limit-reached` beside the common one. The kit cannot drop or rename
  a common scenario, and two switches doing the same thing would confuse a tester. The page's
  label for it stays "Call limit reached".

### 8. One invoice with its line items (B7)

`GET /api/v1/invoices/{invoice_id}` (with `?organization_id=` and the access token, like every
call) answers `{"code": 0, "message": "success", "invoice": {...}}`: the invoice as the list
serves it, plus `line_items`, each `{"item_id", "sku", "name", "quantity", "rate",
"item_total"}` (`item_id` as text, `quantity` a whole number, `rate` and `item_total` numbers,
`item_total` the quantity times the rate). An id POS 1 does not serve (unknown, not a number,
deleted, or held back while late rows are on) answers 404, code 1002, "Invoice does not exist."
The kit's data faults apply as to the list, as the invoice is found among the invoices served.
The list keeps serving invoices without their line items, as Zoho's list does.

The line items are kept by the module beside the invoices (`state.keep`, as "invoice-lines", by
invoice id), so they are in the state file across a restart:

- **The starting five** sell the five items a product feed creates from ERP 1's starting
  products, by SKU: `FG-1001` "Espresso machine" at 1000.00, `FG-1002` "Coffee grinder" at
  405.00, `FG-1003` "Milk frother" at 199.50, `FG-1004` "Water filter" at 75.00 and `FG-1005`
  "Descaling kit" at 125.00, with the `item_id`s `460000000100001` to `460000000100005`: the ids
  POS 1 gives the first five items created after a reset, so they match when the feed creates
  them in that order. Each starting invoice's lines add up to its total (INV-000001: 1 FG-1001
  and 2 FG-1005, 1250.00). They are kept again after each reset.
- **Each invoice added** (by automatic mode, the control page or the control API) gets one to
  three lines, each a different item POS 1 holds (the latest sent for each `item_id`), at the
  item's rate, a quantity from 1 to 5; while POS 1 holds no item, the five starting items above.
  They are drawn from the system's seeded random numbers, so a seed after a reset makes the same
  invoices and lines (R13.9). A deleted invoice's lines are forgotten. A change to an invoice
  leaves its lines as they are, and its total is not worked out from them: a real invoice's total
  also holds taxes, discounts and charges, so a connector must not expect the lines to add up to
  it.
- The lines are not shown on the control page (the kit shows entries only); a program reads them.
- While keys are rewritten, an invoice given a new id is to the module one deleted and one added, so
  it gets new lines drawn: one more way the fault surprises a connector.

- Rejected: line items as a served kind of their own. Automatic mode would add and change lines
  apart from their invoice, and lines could not name the items POS 1 holds, which are received.
- Rejected: line items in a text field of the invoice. A field holds 200 characters, a sale may
  have many lines, and a person editing it on the page could break its shape.

## Threats

- **A real secret leaks through the simulator**: none is held. Any client id and secret are
  accepted and not kept; the refresh token is a fixed made-up value; access tokens are random,
  made up, and kept in memory and in the simulator's state file, where they open nothing but the
  simulator itself. Neither token is logged: the call log keeps the method, path (without the
  query), answer and time; proven by an inner test.
- **A program sends values that break it** (a malformed body, a negative or absurd rate, a page
  size of a million): every field and query value is checked at the edge and refused in Zakya's
  format (a rate must be plain ASCII digits with at most two places); `per_page` is capped at
  200; proven by inner tests. A body is capped at 1 MiB by the app (simulator-app design,
  Threats), refused with 413 past it.
- **Memory exhaustion by refreshing in a loop**: the 1,000 newest access tokens are kept; what was
  received is capped by the kit (10,000 entries a kind).
- The rest is the simulator's own (#131 design, Threats): 127.0.0.1 by default, cross-site changes
  refused, allowed host names only, never in production.

## Risks / Trade-offs

- Every call shape is an assumption (B1 to B6) until the owner checks it against #123 point 7 and
  #88; a wrong one is a change to this module alone.
- While the common sign-in scenarios are on, the token address is answered the same way, as the
  kit applies a call fault to every call of a system. A test switches it off, or sets a share,
  before a refresh is meant to work.
- Undo: remove the module, its entry point line and its tests. Nothing else depends on it.
- A restart while `access-tokens-expired` is on: the first call after it sees the setting as
  switched on since (decision 3 compares settings, and the restarted state has a new one), so
  the tokens kept expire then, as if a test had switched it on again.
- Known limits of the line items, left as they are (found by the independent review): invoices
  kept from before the state file's upgrade to version 3 have no line items; an invoice given a
  new id by a key rewrite gets newly drawn lines; automatic mode's invoices' totals are not the sum
  of their lines (decision 8).

## Open questions for the owner

To check against #123 point 7 (the planned Zakya simulator) and #88 (OAuth2):

1. **B1, the call shapes.** Calls under `/api/v1` with `?organization_id=`, organization `60001`;
   answers `{"code": 0, "message": "success", ...}`, refusals `{"code", "message"}` with 400, 401,
   404 or 429; an unknown organization 400 code 6041. Does #125 call another path (Zakya's
   documentation also shows `/inventory/v1`), and which codes does it act on?
2. **B2, the sign-in.** The refresh-token grant only, at `/oauth/v2/token` under the system's own
   address (Zoho's is a separate accounts host: the connector's token address is a setting of its
   own); access tokens of 3600 seconds in `Authorization: Zoho-oauthtoken`; an unknown refresh
   token answers 400 `invalid_code`; an expired token 401 code 57. Is that the flow #88 settled,
   and should the authorization-code grant be simulated too?
3. **B3, prices.** A price is an item's `rate`, changed on the item; price books are left out. Does
   #125 deliver price books?
4. **B4, refused records.** One item per call; a refused item is 400 code 1001 and not kept, the
   others kept; a duplicate SKU on create refused the same way. Does #125 send items one by one,
   or through a bulk call with per-record results?
5. **B5, invoices.** `GET /api/v1/invoices` with `last_modified_time`, `page`, `per_page` (at most
   200), answering `invoices` and `page_context.has_more_page`; fields `invoice_id`,
   `invoice_number`, `date`, `customer_name`, `total`, `currency_code`, `status`,
   `last_modified_time`. Which fields does the hub read, and does it need line items?
6. **B6, limits.** The common call limit is the per-minute one (429, Retry-After 60, code 44); the
   daily one is its own scenario (429, Retry-After until midnight UTC, code 45). Are those Zakya's
   codes, and does the hub read `Retry-After`?
7. **The kit, later.** The kit now tells a plug-in of a reset (`reset_listeners`), and POS 1 keeps
   its tokens across one by choice (decision 2). Should the kit also offer a plug-in its own
   control-API actions (such as "expire the access tokens now"), or tell it of a scenario
   switched on, so decision 3 can become a button that acts at once?
8. **`last_modified_time`'s format.** Served as `2027-01-04T09:30:00+00:00`; Zoho serves
   `2027-01-10T13:03:20+0000` (no colon in the offset). Kept as it is for now: does the connector
   parse Zoho's form, and should the simulator serve exactly that?
9. **B7, one invoice with its line items (decision 8).** `GET /api/v1/invoices/{invoice_id}`
   answering `invoice` with `line_items` (`item_id`, `sku`, `name`, `quantity`, `rate`,
   `item_total`); 404 code 1002 "Invoice does not exist." for an id POS 1 does not serve. Lines
   name items POS 1 holds; the starting invoices' lines name SKUs `FG-1001` to `FG-1005`, ERP 1's
   starting products, so the hub can post a POS sale to ERP 1 as a sales order and a goods
   movement by SKU. Does the hub read `line_items` this way, which of Zoho's other line fields
   (`line_item_id`, `unit`, `discount`, `tax_id`) does it need, and is 1002 POS 1's code for an
   unknown invoice?
   Confirmed by the owner, 19-Dec-2026, on #123.
