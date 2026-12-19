## Context

Issue 132 (rating yellow, M1.1, blocked by 131) asks for a simulated SAP S/4HANA reached through
SAP Cloud Integration (CPI), as a module of the simulator app of issue 131 (ADR 0040, R13.21). The user
asked for autopilot on the simulators ("since it is simulator, do what is best, autopilot",
17-Dec-2026), so each point below is settled with the simplest option that fits SAP's public API
documentation, the kit and the repo's conventions, and the issue's agreed-design checklist repeats
them for the owner to confirm.

Issues #124 (point 12 lists the behaviour to copy), #125 (the SAP product feed that must run
against it) and #58 (the webhook format) could not be read while this was written. The shapes
that depend on them are assumptions A1 to A7, each marked where it is decided and listed again
under **Open questions for the owner** at the end.

**Renamed at the user's request** (18-Dec-2026: no vendor names in the simulator). The system,
its module, its setting, its source header and this change were first named after the SAP
system it imitates; they are now ERP 1 (`erp-1`, `fcon_simulator.erp`,
`FCON_SIMULATOR_ERP_1_WEBHOOK_URL`, `X-Fcon-Source: erp-1`) and the change `erp-simulator`, its
spec `specs/erp-simulator`. Only the wire paths stay as SAP has them (`/sap/opu/odata/sap/...`),
since a connector calls those; the planning text still says what ERP 1 imitates.

```mermaid
flowchart LR
    connector["SAP connector under test<br/>(#125's product feed)"] -- "sign-in, reads, writes<br/>X-Fcon-Source" --> erp
    test["Acceptance or connector test"] --> api["Control API"]
    person["Developer or tester"] --> page["Control page"]
    subgraph sim["fcon-simulator (one process)"]
        page --> state[("ERP 1's state<br/>products, prices, tokens")]
        api --> state
        erp["erp-1: CPI's read and write iFlows<br/>/systems/erp-1/…"] --> state
        state -- "price added or changed" --> worker["Background sender<br/>(kit, one thread)"]
    end
    worker -- "webhook POST<br/>X-Fcon-Source: erp-1" --> hub["The hub's address<br/>(a test's receiver)"]
```

## Goals / Non-Goals

**Goals:** the `erp-1` simulated system (its sign-in, its read and write iFlows, products
and prices in OData V2 JSON, changes since a time, writes with a security token and a version,
its own failure scenarios, its webhook), and the three kit additions it needs (headers in the
call log, events sent, sending in the background). Added on the user's ask (18-Dec-2026, "in erp try keep
the sales posting and material movements so that pos can send that to erp"): sales orders and
goods movements (material documents) that a program posts, so the hub can post a POS sale into
the ERP (decision 10).

**Non-Goals:** the end-to-end run of #125 (its code does not exist yet; its own change runs it);
a webhook signature (#58 decides it); SAP's Atom XML answers and `$metadata` documents; other SAP
APIs (business partners, and of sales orders and material documents anything but creating and
reading them: decision 10); batch requests (`$batch`); server-driven paging (`__next`).

## Decisions

### 1. One simulated system, `erp-1`, with both iFlows under its address (A1)

The module `fcon_simulator.erp` of `fcon-simulator` (R13.21: every simulated system is a
module of that one package) is listed as one system, `erp-1`, "ERP 1",
which imitates SAP S/4HANA behind CPI. Under its address `/systems/erp-1/`:

- `POST /oauth/token`: the sign-in (decision 5);
- `/http/fcon/read/<SAP path>`: the read iFlow, `GET` only;
- `/http/fcon/write/<SAP path>`: the write iFlow, `PATCH` of one product or price, `POST` of a
  sales order or a material document (decision 10), and `GET` for the token fetch;

where `<SAP path>` is the API's own path, `sap/opu/odata/sap/API_PRODUCT_SRV/A_Product` or
`sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity` (and, since
decision 10, `API_SALES_ORDER_SRV/A_SalesOrder` and
`API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader`), with a key in parentheses for one entity
(`A_Product('FG-1001')`). Each iFlow passes only these entity sets and their single entities;
any other path or method is refused 403 with CPI's plain-text answer (its allow-list), before
the sign-in is checked, as CPI checks the path first.

- Rejected: two simulated systems, CPI and S/4HANA apart. A connector sees one address; CPI's
  sign-in and allow-list and SAP's token and version are one surface to it.
- Rejected: SAP's paths without the iFlow prefix. Issue 132 says the system is reached through
  CPI, and a connector's configured base address must be the one it uses in production.

### 2. OData V2 JSON, with each entity flattened to one kind of entry (A2, A3, A4)

Answers are SAP's OData V2 JSON: a list as `{"d": {"results": [...]}}`, one entity as
`{"d": {...}}`, each with `__metadata` (`uri`, `type`, `etag`); `Edm.DateTimeOffset` values as
`"/Date(<ms>+0000)/"`, `Edm.DateTime` values (the validity dates) as `"/Date(<ms>)/"`; errors as
`{"error": {"code": "...", "message": {"lang": "en", "value": "..."}}}`. JSON is answered
whatever the request asks; `$format=json` is accepted.

- **Products** (`A_Product`, key `Product`): `ProductType`, `BaseUnit`, `ProductGroup`,
  `ProductDescription`, `LastChangeDateTime`. The English description is flattened in from
  SAP's `to_Description` navigation.
- **Prices** (`A_SlsPrcgCndnRecdValidity`, key `ConditionRecord`): `Material`, `ConditionType`
  (`PPR0`), `ConditionRateValue`, `ConditionCurrency`, `ConditionValidityStartDate`,
  `ConditionValidityEndDate` (`9999-12-31` for no end), `LastChangeDateTime`. The rate and
  currency are flattened in from the condition record the validity belongs to; the key is the
  condition record alone, where SAP's validity is keyed by the record and its end date.
- **Query options**: `$filter=LastChangeDateTime gt datetimeoffset'<ISO 8601>'` (the one filter a
  feed needs), `$top`, `$skip`, `$inlinecount=allpages` (giving `__count`), `$select`. A list is
  sorted by key. Any other option, or another filter, is refused 400 naming it, so a connector
  never gets a silently different answer. A list holds every match unless `$top` says fewer;
  there is no server-driven paging.

- Rejected: SAP's shape in full (descriptions and condition records as entities of their own,
  reached by navigation or `$expand`). Each kind of entry would need a join the kit does not have,
  and the page would show three tables where a tester thinks of two. The owner checks the
  flattening against what #124 point 12 and #125 read.

### 3. A fixed starting set; automatic mode makes current and future prices

The starting set is five products of type `FERT`, base unit `PC`, group `COFFEE`: FG-1001
"Espresso machine", FG-1002 "Coffee grinder", FG-1003 "Milk frother", FG-1004 "Water filter",
FG-1005 "Descaling kit"; and six prices in INR, with condition records `0000001001` to
`0000001006`: one for each product (349.00, 129.00, 59.00, 19.90, 12.50), valid from 1 January
2026, and FG-1001's second, 369.00 (`0000001006`), valid from 1 January 2030 with no end. FG-1001's
first price ends on 31 December 2029, as SAP closes a validity when a later one starts; the
others have no end. The spec's one example is FG-1001 throughout. Automatic mode's makers add
products `FG-<n>` with made-up names, and prices for products held, valid from today or a day up
to 30 days ahead (the simulator's clock, so a new price is always current or future), with no
end, drawn from the seed.

- Rejected: a future date counted from the day of the reset. The kit's starting set is a file, so
  it would need a hook, and the starting set would differ from day to day (R13.9 asks for a fixed
  one). The scenario checks the date served, not that it is still ahead, so 2030 passing breaks
  nothing.

### 4. Writes: `PATCH` with `If-Match`, the version from a revision and the change time (A5)

A `PATCH` of one product or one price through the write iFlow changes the fields it names, which
must be non-key fields of that kind, and answers 204 with the new `ETag`; a price whose end date
would fall before its start date once changed is refused 400, and so is a `/Date(ms)/` outside
the years 1 to 9999. A read of one entity answers its version in the `ETag` header and in
`__metadata.etag`, as `W/"<revision>@<change time, ISO 8601 with microseconds>"`; a list carries
each entity's in `__metadata.etag`. The revision is the kit's (decision 8.4): a number the state
gives each change, one more each time, from 1 again after a reset. A write without `If-Match` is
refused 428; with a version that is not the entity's current one, 412 ("changed by someone
else"). The scenario `stale-etag` ("Stale ETag") answers 412 to every write while on.

- Rejected: the change time alone. Two changes at the same clock value (a clock that stands
  still in a test, or a coarse one) would share a version, and a stale `If-Match` would pass.
- Rejected: the revision alone. After a reset the revisions start again from 1, so a version read
  before it could match an entity of the new starting set; the change time, the reset's, tells
  them apart.

### 5. Sign-in by OAuth client credentials; the CSRF token belongs to the sign-in (A5, A6)

`POST /oauth/token` with `grant_type=client_credentials` and any client id and secret in basic
auth answers `{"access_token", "token_type": "bearer", "expires_in": 3600}`. The token is random
(`secrets`), kept in the system's state with its expiry on the simulator's clock, and forgotten at
reset; at most 1,000 are kept, the oldest dropped. An iFlow call without `Authorization: Bearer
<token>`, or with an unknown or expired one, is refused 401 with `WWW-Authenticate: Bearer`.

A `GET` through either iFlow with `X-CSRF-Token: Fetch` answers the sign-in's security token in
the `X-CSRF-Token` header: one token per sign-in, the same on every fetch, valid as long as the
sign-in. A write with no token or another one is refused 403 with `X-CSRF-Token: Required` and the
OData error "CSRF token validation failed". Two scenarios of the system's own: `csrf-fetch-failed`
("CSRF token fetch failed": the fetch answers 500, with no token) and `csrf-token-expired` ("CSRF
token expired": every write is refused as with a wrong token, and the sign-in gets a new token at
its next fetch).

- Rejected: a token tied to a session cookie, as SAP ties it. It would also catch a connector
  that keeps no cookies, but whether CPI in front passes SAP's cookie on is what #124 point 12
  must say (A5); tying it to the sign-in is the looser choice, and a cookie can be added later.

### 6. The system's own answers to the common scenarios

`call-limit-reached` answers 429 with `Retry-After: 60` and `sign-in-expired`, `sign-in-refused`,
`refused-call` and `failed-call` answer their status, each with an OData error body. The scenario
`allow-list-refused` ("iFlow allow-list refused") answers every iFlow call with the allow-list's
plain 403, as when the customer's CPI team has not yet allowed an API. The slow and dropped calls
and the data faults of R13.4 are the kit's, unchanged.

### 7. The webhook: price changes pushed to the hub in the background (A7)

A change listener on prices hears each price added or changed (by a program's write, the page,
the control API or automatic mode) and queues a push; a deleted price pushes nothing. The kit
tells each change while the system's lock is held, with the change time kept with the entry, so
the pushes are queued in the order of the changes and `changed_at` is the entity's own change
time. The listener (and the sign-ins' reset listener) is added once per state, however many apps
are built on it. The push is
a `POST` of JSON to `FCON_SIMULATOR_ERP_1_WEBHOOK_URL`:
`{"event": "price.changed", "condition_record", "material", "amount", "currency", "valid_from",
"valid_to", "changed_at"}` (dates and times in ISO 8601), with `Content-Type: application/json`
and `X-Fcon-Source: erp-1`, a 5-second timeout and no retry. Each push is recorded with
`log_event` as an event (decision 8): its answer is the hub's status and phrase, "failed: <what
went wrong>", or, with no address set, "not sent: no hub address", in which case nothing is sent.
It is sent with Python's own HTTP client (`urllib.request`). No signature until #58 says which.

- Rejected: sending in the listener itself. It runs under the system's lock, so a slow hub
  would hold up every call, the page and automatic mode.
- Rejected: `httpx2`, the product's HTTP client, as a dependency of the simulator: a runtime
  dependency (and its ADR) for one plain POST.
- Rejected: retries. A test wants one push per change, and the events table shows a failure;
  #58 may ask for retries later.

### 8. Four kit additions, in `fcon-simulator`

1. **A header in the call log.** `SimulatedSystem(call_headers=("X-Fcon-Source",))` names
   request headers whose values the call desk keeps on each `Call` (`headers`, cut to 200
   characters, empty when not sent), shown as one column each in the page's calls table and as
   `"headers": {"X-Fcon-Source": "..."}` in the control API's calls. A system without it is
   unchanged.
2. **Events sent.** `Event(at, event, key, answer)`, `state.log_event(event)` and
   `state.events()` (newest first, the last 200, cleared by reset), shown as a table "Events sent"
   (When, Event, Key, Answer) in the system's section of the page, refreshed with the other live
   parts, and as `GET /api/systems/<name>/events` (and in the system's whole state). Only a
   system declared with `sends_events=True` shows the table, which says "Nothing yet." while
   empty. (Since the control page's redesign, simulator-app decision 9, the table is
   "Events sent to the hub", on the system's Sent tab, beside the hub's address.)
3. **Sending in the background.** `state.in_background(job)` runs a plain function on the
   system's one background thread, in the order given, whatever thread or loop the change came
   from; a job's error is logged in one line and the next job runs; at reset, jobs not yet
   started are dropped. At most 1,000 wait; past that a job is refused and the plug-in records
   "not sent: too many waiting". Each reset starts a new generation of the background: the job
   running at a reset is from the generation before, and an event it logs is not kept, so the
   fresh events list holds only what happened since the reset.
4. **A revision per entry.** `state.revision(kind, key)`: a number the state gives each add,
   change and key rewritten, one more each time, from 1 again after each reset, for a plug-in's
   versions (decision 4). Change listeners are told while the lock is held, with the change time
   kept, so they hear the changes in the order made.

- Rejected: each plug-in doing these alone. The page and the control API are the kit's, a
  plug-in cannot add a column or a table to them, and the POS simulator (#133) has a source
  header and events too.
- Rejected: an asyncio task on the app's loop when the change came from it, a thread otherwise.
  Changes come from the loop (automatic mode, async routes) and from threads (plain routes, the
  control API's); two paths would be two ways to fail, for no gain at a few pushes a second.

### 9. Kept across a restart, in the simulator's state file

The state file of #131 (its design decision 3) also keeps what this change adds: each entry's
revision and the last one given, so a key added again after a delete still gets a newer revision
after a restart; the events sent; each call's headers; and ERP 1's sign-ins, through
`state.keep` as "sign-ins" (the bearer token, its expiry and its security token), so a program
signed in before a restart is still signed in after it. The file's schema is version 2; a file of
version 1 is refused with the step to take (delete it, or name another).

- Rejected: forgetting the sign-ins at a restart. A real CPI tenant does not forget a valid token
  when nothing changed, and a connector under test would see a 401 the real pair never gives.
- Rejected: migrating a version 1 file. None was ever released; the simulator starts again from
  each system's starting set.

### 10. Sales orders and goods movements posted through the write iFlow (A9, A10)

Asked by the user on 18-Dec-2026 so the hub can post a sale of POS 1 into ERP 1: a sales order
for what was sold and a goods movement taking it out of stock. Both follow SAP's standard
released OData V2 APIs, reached through the write iFlow with the same sign-in and security token
as a price's change, and read back through the read iFlow.

- **Sales orders** (A9), `API_SALES_ORDER_SRV`, entity set `A_SalesOrder`: a `POST` of the
  header with its items as a deep insert in `to_Item`. The header names `SalesOrderType`,
  `SalesOrganization`, `DistributionChannel`, `OrganizationDivision`, `SoldToParty`,
  `PurchaseOrderByCustomer`, and may name `SalesOrderDate` (today on the simulator's clock when
  it does not); each item names `Material`, `RequestedQuantity` and `RequestedQuantityUnit`.
  ERP 1 gives the order the next number, `1000000001` first, and its items `10`, `20` and on.
- **Material documents** (A10), `API_MATERIAL_DOCUMENT_SRV`, entity set
  `A_MaterialDocumentHeader`: a `POST` of the header with its items as a deep insert in
  `to_MaterialDocumentItem`. The header names `GoodsMovementCode` (`01` to `07`, SAP's codes;
  `03` is a goods issue) and may name `PostingDate` (today when it does not); each item names
  `Material`, `Plant`, `StorageLocation`, `GoodsMovementType` (such as `251`, a sale without a
  sales order), `QuantityInEntryUnit` and `EntryUnit`. ERP 1 gives the document the next number,
  `4900000001` first, `MaterialDocumentYear` the posting date's year, and its items `1`, `2` and
  on. One document is reached by its whole key, as SAP's is:
  `A_MaterialDocumentHeader(MaterialDocumentYear='2027',MaterialDocument='4900000001')`.
- **The answer** is SAP's: 201 with the document as one entity, `{"d": {...}}`, its items in
  `to_Item.results` (or `to_MaterialDocumentItem.results`), each with its own `__metadata`; the
  document's address in `Location` and its version in `ETag`, as a read gives it. A key field
  sent (`SalesOrder`, an item's number) is refused: ERP 1 numbers them.
- **Refused, 400, in the ERP's error object, with nothing made**: a body that is not a JSON object;
  a property the entity does not take, named; a required one missing; a text longer than SAP's
  field (a unit 3 characters, a plant or storage location 4, a sold-to party 10, a purchase
  order 35); a quantity that is not a number above 0 with at most 3 places; no item, or more
  than 1,000; a date that is not one; a goods movement code outside `01` to `07`. A material ERP 1
  does not hold as a product is refused as SAP refuses it, "The material FG-9999 does not exist
  or is not activated.", and so is a unit other than the product's base unit ("Unit EA is not
  defined for material FG-1001."). One bad item refuses the whole document, as a deep insert is
  one step in SAP. Without the sign-in's security token, 403 as for a price.
- **Read back** through the read iFlow, as products and prices are: the list (with the same
  query options) and one entity, with `$expand=to_Item` (or `to_MaterialDocumentItem`) to have
  the items inside, and `$select` naming the navigation too. Without `$expand` the items are not
  in the answer (no `__deferred` link is served). The item sets themselves (`A_SalesOrderItem`,
  `A_MaterialDocumentItem`) stay off the allow-list: a program reads items with their document.
- **Kept as two served kinds and two received kinds.** The headers are the served kinds
  `sales-orders` ("Sales orders") and `material-documents` ("Material documents"): each a data
  tab on the control page, held, versioned and read like products and prices, changed or
  deleted by a person, and made in automatic mode (orders of made-up sold-to parties, goods
  issues with code `03`, today). Their items are the received kinds `sales-order-items` ("Sales
  order items") and `material-document-items` ("Material document items"), one entry per item
  sent, numbered as it comes, as POS 1 keeps the items it is sent: shown on the page among what
  ERP 1 was sent, never changed by automatic mode or a person, kept in the state file across a
  restart, emptied by a reset. A document made in automatic mode or by a person has no items.
  A posted document's number is the next of its posting range (sales orders 1000000001 to
  1099999999, material documents 4900000001 to 4909999999) after those held and those named by
  an item sent, so a deleted document's number is not given again while its items are kept.
  Automatic mode numbers the documents it makes in a range of their own (1100000001 on,
  4910000001 on), as SAP gives each kind of document its own number range: a made document,
  which has no items, never takes a deleted posted document's number and so its items. A
  person adding a document on the page chooses its number.
- **Checked lengths and values**, SAP's field lengths: `SalesOrderType` and `SalesOrganization`
  4, `DistributionChannel` and `OrganizationDivision` 2, `SoldToParty` 10,
  `PurchaseOrderByCustomer` 35 (all six required), `Material` 40, `Plant` and `StorageLocation`
  4, `GoodsMovementType` 3, a unit 3; a quantity as text ("2") or a number, above 0, below
  10,000,000,000, at most 3 places, kept and served with 3 places ("2.000"); a date as
  `/Date(ms)/` or an ISO day. Items come as a list or as `{"results": [...]}`, both of which SAP
  takes. A kind (or its items) holding the kit's 10,000 entries refuses one more document, 400,
  saying which is full.
- **A key in a path**: a sales order's alone and quoted (`A_SalesOrder('1000000001')`) or named
  (`A_SalesOrder(SalesOrder='1000000001')`); a material document's names its year and its
  number, in any order; a year that is not the document's is 404. `$expand` names the items'
  navigation and nothing else (400 otherwise; products and prices take no `$expand`).
- **Failure scenarios** apply as to every call: the common call faults answer before the post is
  made (nothing is kept), `allow-list-refused` refuses it, `csrf-token-expired` refuses it as a
  wrong token. `stale-etag` does not apply: a post sends no version.
- **Not simulated**: changing, cancelling or deleting a posted document through the API (SAP's
  `PATCH`, the material document's cancellation); stock: a goods issue is never refused for lack
  of stock, and ERP 1 keeps no stock figures; pricing: a sales order carries no amounts; checks
  of the sales area, sold-to party, plant and storage location against SAP's customizing, which
  ERP 1 does not have (any value of the right length is taken).

- Rejected: the items as served kinds of their own. Automatic mode would change an item's
  document apart from its key, and each item needs a key of two fields the kit's entries do not
  have.
- Rejected: the items kept out of sight by the module (`state.keep`). A tester could not see on
  the page what the hub posted, only that a document came.
- Rejected: the headers as received kinds. A read through the read iFlow needs each one's change
  time and version, which the kit keeps for served kinds only, and the page shows a served kind
  as a tab.

## Threats

- **A page on another site, or a caller of the control API, makes the simulator call an address
  of its choice** (requests from the developer's machine to its network): the webhook's address
  comes only from a setting read at start, never from the control API, the page or a call; it
  must be `http` or `https`, else the simulator refuses to start. Proven by an inner test.
- **A connector's credentials leak through the simulator**: it holds no secret. Any client id and
  secret sign in and are not kept; its tokens are random, made up, expire in an hour and are
  forgotten at reset; nothing of the hub's is held (no webhook secret until #58). The tokens it
  made are kept in its state file, which grants nothing but calls to the simulator itself.
- **Bad input from a program**: every `PATCH` body is checked (known non-key fields, a decimal
  amount, an ISO date, a three-letter currency) and every query option (the one filter form,
  `$top` and `$skip` whole numbers up to 10,000), and refused 400 with an OData error saying
  what is wrong; a key in a path is parsed strictly. Header values in the call log are cut to 200
  characters and escaped by the page (Jinja2 autoescape). Proven by inner tests.
- **Exhausting memory or threads**: at most 1,000 tokens, 200 events and 1,000 waiting pushes per
  system; one background thread; a push times out after 5 seconds. A posted document holds at
  most 1,000 items, and the kit's 10,000 entries a kind bound the documents and items kept.
- **Bad input in a posting**: every property of the header and of each item is checked (known,
  required, text within SAP's length, a quantity above 0, a date, a held material in its base
  unit) before anything is kept, and refused 400 naming it. Proven by inner tests.
- **A push sent somewhere else than the address set**: the push follows no redirect (a 3xx is
  recorded as the hub's answer) and uses no proxy setting from the environment. Proven by inner
  tests.
- **It runs in production by mistake**: unchanged from issue 131 (the simulator refuses to
  start, and it is not in the product's image).

## Risks / Trade-offs

- A connector that passes here may still fail on the real pair where an assumption is wrong
  (A1 to A7); each is a question to the owner below, and each is a small change to this package
  alone.
- The flattened prices and products are not SAP's full shape; a connector that navigates or
  expands will be refused (400), loudly, rather than served something else.
- A push already being sent when a reset happens still reaches the hub: only its event is
  dropped, so the hub may receive one push about data from before the reset that the events
  table never shows.
- Known limits of the postings, left as they are (found by the independent review): past the end
  of a number range the next post is refused with 409 in the kit's format, not the ERP's error;
  deleting the highest made document lets the next made one take its number again, which a real
  ERP never does; a document's items no longer match it once its key, or a material document's
  year, is rewritten on the page, so `$expand` finds none; a `__metadata` property in a posted
  body is refused, though many OData V2 clients send one; `GoodsMovementType` is checked for its
  length only, not against SAP's list of movement types.
- Undo: the module is new; removing it, its entry point line and its tests removes it. The kit's additions change nothing for a system that does not use them.

## Open questions for the owner

To check against #124 point 12 (and #125's needs) and #58; drafted as comments on those issues.

- **A1. The iFlow paths.** Read `/http/fcon/read/<SAP path>` and write `/http/fcon/write/<SAP
  path>`, `<SAP path>` being the API's own; any other path refused 403 by the allow-list, before
  the sign-in. Are those the iFlows' paths, and is the allow-list per iFlow?
- **A2. The answer format.** OData V2 JSON (`d.results`, `/Date(...)/`, SAP's error object); no
  XML, no `$metadata`, no `$batch`, no server-driven paging (`__next`). Does the connector need any
  of them?
- **A3. Products.** `A_Product` with `Product`, `ProductType`, `BaseUnit`, `ProductGroup`,
  `ProductDescription` (flattened from `to_Description`), `LastChangeDateTime`; changes read with
  `$filter=LastChangeDateTime gt datetimeoffset'...'`, paged with `$top`, `$skip` and
  `$inlinecount`. Right fields, right filter?
- **A4. Prices.** `A_SlsPrcgCndnRecdValidity` flattened with its condition record, keyed by
  `ConditionRecord`, condition type `PPR0`, validity dates with `9999-12-31` for no end, and a
  `LastChangeDateTime` the simulator keeps (SAP's validity has no such field). Which entity, which
  condition type and which change time does the connector read?
- **A5. Writes.** `PATCH` of one entity with `If-Match` (428 without, 412 when stale) and
  `X-CSRF-Token`, the token fetched with any `GET` and `X-CSRF-Token: Fetch`, valid for the
  sign-in. Does CPI pass SAP's session cookie on, so the token is tied to it? Which writes does
  the hub make (prices only, products too)?
- **A6. Sign-in.** OAuth 2.0 client credentials at `/oauth/token`, a bearer token valid an hour;
  401 without one. Is that the customer's CPI sign-in, or basic auth or a client certificate?
- **A7. The webhook (#58).** On a price added or changed, a `POST` of `{"event": "price.changed",
  "condition_record", "material", "amount", "currency", "valid_from", "valid_to", "changed_at"}`
  with `X-Fcon-Source: erp-1`, to `FCON_SIMULATOR_ERP_1_WEBHOOK_URL`; no signature, no
  retry, nothing on a deleted price. What body, signature, retries and events does #58 settle on?
- **A8. Compatibility points a connector may meet.** Each is refused here, loudly, and may not be
  on the real pair: a security token fetch (`X-CSRF-Token: Fetch`) on the service root or on
  `$metadata` is refused 403 by the allow-list (only the entity sets pass); `sap-client` and
  `$orderby` are refused 400 as unknown query options; client credentials sent in the form body
  of `/oauth/token`, not in basic auth, are refused 401; and offset paging (`$skip`) over a list
  of the changes since a time can skip an entity deleted between two pages. Which of these does
  the connector do, and should the simulator take it?
- **A9. Sales orders (decision 10).** Follows SAP's `API_SALES_ORDER_SRV` (Sales Order (A2X)): a
  `POST` to `A_SalesOrder` through the write iFlow, with `X-CSRF-Token`, a deep insert of the
  header (`SalesOrderType`, `SalesOrganization`, `DistributionChannel`, `OrganizationDivision`,
  `SoldToParty`, `PurchaseOrderByCustomer`, `SalesOrderDate` optional) and its items in `to_Item`
  (`Material`, `RequestedQuantity`, `RequestedQuantityUnit`); 201 with `SalesOrder` from
  `1000000001` and items `10`, `20`, ...; an unknown material or a unit other than the base unit
  refused 400 and nothing made; read back with `$expand=to_Item`. To confirm on #124: is this the
  API and the iFlow the hub posts a POS sale through (or a billing document, or a sales order
  without charge), which order type and sales area the customer uses, and whether the hub sends
  its own item numbers or a `PurchaseOrderByCustomer` to find an order again?
  Confirmed by the owner, 19-Dec-2026, on #124.
- **A10. Material documents (decision 10).** Follows SAP's `API_MATERIAL_DOCUMENT_SRV` (Material
  Documents - Read, Create): a `POST` to `A_MaterialDocumentHeader` through the write iFlow, with
  `X-CSRF-Token`, a deep insert of the header (`GoodsMovementCode`, `PostingDate` optional) and
  its items in `to_MaterialDocumentItem` (`Material`, `Plant`, `StorageLocation`,
  `GoodsMovementType`, `QuantityInEntryUnit`, `EntryUnit`); 201 with `MaterialDocument` from
  `4900000001`, `MaterialDocumentYear` and items `1`, `2`, ...; one document read by its two-field
  key. No stock is kept, so a goods issue is never refused for lack of stock. To confirm on
  #124: does the hub post goods issues for POS sales at all (or does the sales order's delivery
  move the stock in SAP), with which movement type (`251`?), plant and storage location, and
  should the simulator keep stock and refuse an issue that would make it negative?
  Confirmed by the owner, 19-Dec-2026, on #124.
