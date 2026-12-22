## Context

The connector kit (#118, ADR 0041) declares a package as one `ConnectorPackage`; #88 (ADR 0044)
lets its connection sign in with OAuth2, the hub's worker getting one token per side and the
package's code calling only `ctx.http.signed_in`, which sends the token to the side's base
address's origin alone. #58 (ADR 0043) takes pushed events through a webhook receiver and asks a
pushed dataset's source to `fetch` the records an event names, and to `list_all` on its flow's
schedule. The simulated ERP 1 (#132) answers as SAP S/4HANA behind a CPI pass-through iFlow, but
its products and prices are flat and its reads filter only by change time.

This change builds issue 124's agreed design (owner, 21-Dec-2026, points 1 to 6) with the owner's
change of 22-Dec-2026 (one iFlow, two entry points, one client by default), reads only. ADR 0047
holds the lasting choice: SAP through one pass-through iFlow, SAP's data model on our side. This
file holds the rest.

```mermaid
flowchart LR
    flow["flow package<br/>sap.stream(&quot;products&quot;)<br/>sap.stream(&quot;prices&quot;)"] --> src["ProductSource / PriceSource<br/>read, list_all, fetch"]
    src --> odata["OData client<br/>allow-list check, key paging,<br/>who refused"]
    odata -- "ctx.http.signed_in<br/>read side's token" --> read["CPI iFlow fcon<br/>/http/fcon/read (role fcon.read)"]
    worker["hub worker"] -- "client credentials" --> token["CPI token address"]
    read -- "Cloud Connector" --> s4[("SAP S/4HANA<br/>API_PRODUCT_SRV<br/>API_SLSPRICINGCONDITIONRECORD_SRV")]
    write["/http/fcon/write (role fcon.write)<br/>empty allow-list until #154"] -.-> s4
    s4 -. "price push (#155)" .-> hook["hub webhook receiver (#58)"] --> src
    pkg["package files<br/>iflow/ source + allow_list.toml"] -- "build script" --> zip["fcon-iflow.zip<br/>imported into CPI"]
```

## Goals / Non-Goals

**Goals:** the package (connection, two streams with read, list-all and fetch, the self-check),
the iFlow source and its build script, inner tests against a fake of the kit's web client
(the product never imports the simulator, ADR 0040), acceptance
scenarios against the simulator, and ERP 1 grown to SAP's shape for what is read.

**Non-Goals:** writes (#154); SAP's own price pushes (#155); the write side falling back to the
read side's client, the "same client" line and the shared-client warning (#154, the owner's
answer 2); one dataset polled, compared and pushed, and a polled dataset split by hash (#164,
the owner's answer 1); plants, storage and valuation (R13.19); extraction views with change
tracking.

## Decisions

### 1. The connection holds the iFlow's runtime address; the connector adds the entry point

`base_url` is the CPI runtime's address (`https://<tenant>.it-cpi....hana.ondemand.com`); a read
goes to `<base_url>/http/fcon/read/<SAP path>`, and a write (#154) will go to `/http/fcon/write`.
The OAuth2 declaration names `base_url`, so the token goes only to that origin. A side therefore
can't be pointed at the other side's entry point by a typo, and point 3 ("the connector, not the
flow, picks the side") holds in code. Rejected: each side's full entry-point address as its
setting (the issue's first wording): one setting more to get wrong, and the read side could be
given `/write`, where only CPI's role check would stop it.

### 2. Records keep SAP's field names; related records nest in the product

A product record is `Product`, `ProductType`, `BaseUnit`, `ProductGroup`, `LastChangeDateTime`,
`ProductDescription` (in the connection's language, else null), `Barcodes` (a list
of `AlternativeUnit`, `ProductStandardID`, `IsMainGlobalTradeItemNumber`), `SalesAreas` (a list of `SalesOrganization`,
`DistributionChannel`, `ProductSalesStatus`, `IsMarkedForDeletion`) and `SalesTaxes` (a list of
`Country`, `TaxCategory`, `TaxClassification`). A price record is `Material`,
`SalesOrganization`, `DistributionChannel`, `ConditionType`, `ConditionValidityStartDate`,
`ConditionValidityEndDate` (dates as ISO days), `ConditionRateValue` (a decimal),
`ConditionCurrency`, `ConditionQuantity`, `ConditionQuantityUnit`, `ConditionIsDeleted` and
`ConditionRecord`; its key is
`<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`, kept in a
field `PriceKey`. SAP's names let SAP's documentation answer "what is this field", and a route's
mapping (#125) is where destinations' names belong. Rejected: friendly names (`name`, `barcode`,
`sales_org`): a translation table nobody can check against SAP. Rejected: the condition record
number as the key: SAP gives a new number when a price is re-created, and the agreed key is the
business one (point 3).

Every barcode is kept with its unit (the owner, 22-Dec-2026): SAP marks a main one for each unit of
measure, such as the piece and the carton, so the connector does not choose; a route does (#125).
Rejected: the base unit's main one alone, which would lose the others.

### 3. Reads page by key, never by `$skip`

A list read asks `$orderby` the key (or the change time, then the key) with `$top` 200 and a
`$filter` that starts after the last key read, and follows `__next` when SAP gives it. A read by
change time asks `LastChangeDateTime ge <position less the look-back>`; after a page whose last
row changed at `t` with key `k`, it first reads the rest of `t` (`LastChangeDateTime eq t and
<key> gt 'k'`), then `LastChangeDateTime gt t`, so a page of rows that all share one change time
never loops. A block's position is its last row's change time. Rejected: `$skip`, which skips or
repeats rows when SAP adds or changes one between pages (the issue's point 10 asks for key
paging).

### 3b. Prices are found changed by SAP's day count, on the condition record (review round 1)

SAP's validity entity has no change time. The condition record shows one (`LastChangeDateTime`,
which may be null), but SAP's documentation points to another way to ask what changed: the virtual filter `NumberOfDaysSinceLastChange` (0 for today, -1 for a record
never changed since it was created) and its `CreationDate`. So the stream "prices" reads
`A_SlsPrcgConditionRecord` with `$expand=to_SlsPrcgCndnRecdValidity`, one price per validity:
a read from a position asks, in two queries, `ConditionType eq '<type>' and
NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange le <d>` and `ConditionType eq
'<type>' and CreationDate ge datetime'<day>'`, where `<d>` counts the whole days from the position,
less the look-back, to now, plus one for SAP's time zone. Both page by `ConditionRecord`, the
condition record's whole key, so a record's validities come together and none is skipped at a
page's edge. A block's position is the time the read began. Each read reads whole days again;
the hub's fingerprints drop what did not change. A sales area is filtered on the validities
after the read (OData V2 can't filter on a related record). `list_all` reads every condition
record of the type the same way; `fetch` reads the validity by its five fields. A price record
has no `LastChangeDateTime`. Rejected: a change time on the validity (the simulator's until now):
real SAP refuses the filter. Rejected: an extraction view with change tracking: which exist on
the customer's release is still open (the owner's paper).

### 3c. Corrections from the self review, against SAP's published API definitions

Checked against SAP's own definitions of the two services (pricing 1.2.0, and the product API):

- A product's tax classifications are `to_ProductSalesTax`; `A_Product` has no `to_SalesTax`.
- `A_Product`'s `LastChangeDateTime` may be null (a product not changed since SAP added it). A
  first read therefore lists by key, as `list_all` does, and its record keeps null.
- **A block's position is only as far as the read has safely come.** The hub seals a long read
  part way and goes on from the last block's position, so a read not ordered by change (a first
  read, and every read of the prices) gives its new position with its last block alone, and the
  old one with every block before: the greatest change time seen for products, the time the read
  began for prices.
- SAP's times are finer than the millisecond its JSON shows, so `eq` a shown time can match
  nothing. After a full page ending in the millisecond `t`, the read takes the whole of `[t, t +
  1 ms)` by key, then goes on from `t + 1 ms`. Rows sharing one change time never loop.
- A price is for a quantity: `ConditionRateValue` per `ConditionQuantity` `ConditionQuantityUnit`
  (349.00 per 100 PC). Both are kept, and `ConditionIsDeleted`, SAP's deletion flag on the
  condition record, as it is (the owner's answer 3, the same rule).
- The day count is in SAP's current documentation but not in the 1.2.0 definition, so a release may
  lack it. The self-check looks for every field the package reads in each API's `$metadata`, and
  fails naming those that are missing, before a flow runs.

### 3d. All prices are read; a special price's key says what it is special for (the owner, 22-Dec-2026)

SAP keeps special prices under the same condition type as the general one: a customer's, a price
list's, a plant's, a blocked price's. The agreed key (point 3) leaves those out, so a special
price would overwrite the general one. The owner chose to read them all. A price record gains
`SpecialFor`, the validity's other filled key fields by SAP's names (`{"Customer": "4711"}`,
`{"ConditionReleaseStatus": "A"}`), empty for a general, released price, and `PriceKey` gains
`|<Field>=<value>` for each, in the names' order. A general price's key is unchanged. In every part `%` is
written `%25` and `|` `%7C`, so a key splits one way only. A field counts as filled when it is a
text neither empty nor three zeros or more (SAP's empty number), and is not one that describes the record
rather than its key (its number, dates, application, processing status, scale base, ETag, the
`BPFor...` copies). `fetch` asks SAP by the key's five first parts and keeps the row whose own key is
the one asked for. Rejected: a fixed list of extra fields (`Customer`, `PriceListType`): a price
special for anything else would still collide, unseen. #125's routes choose which prices a store
gets; `SpecialFor` empty is the general price.

### 3e. Corrections from the adversarial review, round 1

- **The hub never handed a poll its position.** A seal kept the position on the dataset, while the
  worker reads the slice's, which nothing wrote: every poll of every connector read everything
  again. A seal now writes each slice's position too (`fcon_server.data.sealing`).
- **A position says what was read**: `{"at": <time>, "of": <what>}`, where `of` is the condition
  type (and the sales area, when one is read alone) for prices, and the language for products.
  When an operator changes one, the next read reads everything: what changed since the last read
  would miss all that did not.
- A first read of the products ends no later than when it began: a product changed after the read
  passed it is then found by the next one.
- **A part is never taken for the whole**, since a full comparison deletes what a read lacks: a
  navigation SAP left out or gave in part fails the read; SAP's next page is followed after an
  empty page too, and one that is no address, or was given before, fails the read.
- A price with no material (or another empty part) is fetched without asking for that part: SAP
  may keep it empty or null, and the row's own key settles it.
- The iFlow removes the caller's `CamelHttpPath`, `CamelHttpQuery` and `CamelHttpUri` once it has
  built SAP's address, or CPI's receiver would add the path again. It waits 25 s for SAP, less
  than the hub's 30 s, so its own 504 reaches the hub.

Not handled: a redirect from SAP to another path of the same CPI tenant is followed by the hub's
web client; it takes SAP itself to send it, and it reaches only what the client's roles allow.

### 3f. Corrections from the adversarial review, round 2

- Only three zeros or more are SAP's empty number (3d): `0` and `00` are codes, such as an exempt
  customer's tax classification or a division, and a price for one has a key of its own.
  Only names spelled as SAP's, with a capital first, make a price special.
- A price SAP gives no amount is read without one, as one without a quantity is.
- A poll that finds nothing keeps the position it brought: the hub now opens the read's own slice
  for a position as it does for a closed time, so an empty price poll does not ask an ever longer
  span of days.
- After an operator changes the condition type, or a flow a slice's sales area, the prices read
  before stay in the dataset: only a full comparison deletes what is no longer read, and a polled
  dataset has none until #164.

### 3g. Corrections from the adversarial review, round 3

- A price is fetched only with its condition record: SAP leaving it out would otherwise empty the
  amount of a good price. The fetch fails instead.
- A next page off the allow-list fails without repeating its path, which may hold a key.
- The Postgres connector resumes a read by a column of dates at the whole day its look-back
  reaches: the hub now hands it a real position, and the day before would have been left out.
- The README has the customer create the roles `fcon.read` and `fcon.write` first.

### 3h. Corrections from the adversarial review, round 4

- SAP answers an empty number as `0` (`SalesDocumentItem`, `ConfigurationNumber`): in the fields
  it keeps as numbers any zeros are empty, elsewhere three or more (3d).
- The iFlow's adapters carry the property names of CPI's own exports (`locationID`,
  `allowedRequestHeaders`, `allowedResponseHeaders`, `maximumBodySize`), compared with two
  published exports: CPI ignores a name it does not know.
- A product's sales areas, taxes and barcodes are sorted: SAP promises no order, and another one
  would be a change that never happened.
- A Postgres first read takes the rows without a change time first: the hub may save a long read
  part way, and the next one asks only from a time.
- The README names the settings to raise for a slow SAP: the fetch batch and the read's time limit.

### 3i. Correction from the adversarial review, round 5

A product made after the first read and never changed has no change time (3c), so no read by change
time would find it, while its prices would come. A read from a position therefore first asks, by
key, the products whose `CreationDate` is from the day before the position, as the prices' does
(3b); these blocks keep the old position. ERP 1 serves and filters its products' `CreationDate`.

### 3j. The look-back, found by the full CI run

Once polls had a real position (3e), a row turning up late was missed: the hub never took the
dataset's look-back off it, which reading everything each time had hidden (HC-04; #149, point 2).
A changes-only read now starts the look-back in force, the operator's, else the code's, before the
position: when it is a time, a day, or an object whose `at` is one, as this connector's. A source
that gives back the position it was handed moves nothing, or empty polls would go back for ever.
The connectors' own overlaps stay, on top of it: rows read twice are dropped.

### 4. Every call is checked against the package's own allow-list before it is sent

The allow-list file (`allow_list.toml`, in the package) names each entry point's calls as a method
and a path under the entry point (`GET sap/opu/odata/sap/API_PRODUCT_SRV/A_Product`,
`.../$metadata`). The OData client refuses, as `Fail`, a call whose path is not on the read list,
before it is sent; CPI refuses it too. The same file gives the iFlow's externalized parameters
and the version the package needs. Rejected: trusting CPI's allow-list alone: a mistake in a
package version would show only as a 403 at the customer's.

### 5. Who refused: CPI's header first, the answer's shape second

The iFlow marks its own answers `X-Fcon-Source: cpi` and SAP's `X-Fcon-Source: sap`. A refusal
(4xx) fails the read with "SAP Integration Suite refused <what>: <why>" or "SAP refused <what>:
<SAP's message>", SAP's message read from its OData error object and cut to 300 characters. Any
other refusal gives its status alone ("it answered 400"): its text may repeat what was sent. With
no header, an OData error object means SAP, and a 403 is CPI's role check, before the iFlow ran: it
names the role to give (`fcon.read`). A route failure is the iFlow's own 502 or 504, marked `cpi`. The
iFlow drops every `sap-*` option of the caller's query and sets `sap-client` itself. 401 is the hub's (`TokenRejected`, #88); 408, 425, 429
and 5xx are passing (`Retry`, the web client's). Each read sends `X-Correlation-Id`, a new UUID per
read, and logs it with the read's start, so a failed read can be found in CPI's message monitor.
Rejected: one generic "the call failed": the operator could not tell a CPI setup problem from SAP
data.

### 6. Fetch by key is one filtered read per key; pushes are trigger events

A push names a price by its key (a trigger event, #58); `fetch` splits the key into its five
parts and reads `A_SlsPrcgCndnRecdValidity` with `$filter` on all five, quotes doubled, one call
per key; a key not found is `Deleted(key)`. A product is read the same way, by
`$filter` on `Product`: a key never goes into a path, where a quoted `/` or `..` could name
another SAP address. Rejected: the push carrying the whole record: SAP's outbound side (#155) would
need the connector's record shape, and a read gives the record as it is now, not as it was when
pushed.

### 7. The iFlow's source is a directory of plain files; the build is a Python module

`src/fcon_connector_sap_s4_cpi/iflow/` holds the iFlow project as CPI exports it unzipped
(`META-INF/MANIFEST.MF`, `.project`, `src/main/resources/scenarioflows/integrationflow/fcon.iflw`,
`parameters.propdef`, a Groovy script that checks the allow-list). `python -m
fcon_connector_sap_s4_cpi.iflow <out.zip>` writes the zip with the standard library, filling
`parameters.prop` with each entry point's allow-list and the version from `allow_list.toml`.
Inner tests check the zip's files and parameters; the owner checks once in the CPI sandbox that
it imports and runs, and that the read user is refused at `/write` (owner, 22-Dec-2026, point 5).
Rejected: keeping the exported zip in git: a binary nobody can review, and two copies of each
allow-list.

### 8. The self-check reads `_info`, then each service's `$metadata`

`check` runs on each set side. On the read side it signs in through the first call, reads
`/http/fcon/read/_info`, fails when the version's major differs from the package's or is older,
and fails naming each call of the package's read list that `_info`'s allow-list lacks; then it
reads `$metadata` of `API_PRODUCT_SRV` and `API_SLSPRICINGCONDITIONRECORD_SRV`, and looks for each
field in its own entity set's type. The streams are
tried by the kit's self-check as for any package (their first block). The write side is not set in
this version, so it reports "write side not configured" (#154). Rejected: checking
`$metadata` alone: a missing allow-list entry would surface only in a run.

### 9. Prices are split by sales area through a table of slices; products stay one slice

The hub plans a polled dataset as one slice or as a table of slices, a row per slice with its own
source; it plans hash buckets only for a pushed dataset (`fcon_server.worker.plans`). So the
stream "prices" takes an option `sales_area` (`"1000/10"`), which adds `SalesOrganization eq
'1000' and DistributionChannel eq '10'` to every read, list and fetch, and a flow gives each store
row its own prices stream (`fc.Slice("north", source=sap.stream("prices", ...,
sales_area="1000/10"))`). Products are read as one slice; splitting them by hash waits for #164, and their scheduled comparison runs, until then, on a dataset the hub
treats as pushed (`Events()` with no webhook) with a flow schedule. Rejected: `ByValue` splits on
the dataset: the hub fails such a plan ("read it from a table").

### 10. ERP 1 keeps its flat entries and serves SAP's related records from them

The simulator's kit holds flat entries (its control page edits them). A product entry gains
`GlobalTradeItemNumber`, `SalesAreas` (`1000/10, 2000/10:02`, a status after the colon) and
`TaxClassification`; `$expand` of
`to_Description`, `to_SalesDelivery`, `to_ProductSalesTax` and `to_ProductUnitsOfMeasure/
to_InternationalArticleNumber` builds SAP's related records from them, and the flat helper fields
are not served at the top level. A price entry gains `SalesOrganization` and
`DistributionChannel`. `$filter` takes a conjunction of comparisons (`eq`, `gt`, `ge`) on a kind's
fields, `$orderby` takes its fields. A push becomes `{"id", "key", "time", "source": "erp-1",
"type": "price.changed"}`, signed `X-Fcon-Signature: sha256=<hex>` with the setting
`FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET` (unsigned when unset). Two failure scenarios join the
module's: `old-iflow` (`_info` answers version 0.9.0) and `erp-refuses-products` (a read of
`A_Product` answered 403 by the ERP with its OData error "No authorization for API_PRODUCT_SRV",
marked `sap`). Rejected: nested entries in the
kit: a change to the kit and its control page for every system, for one module's need.

## Threats

- **A stranger on the internet** calls CPI's entry points: CPI requires the OAuth2 token and the
  role; the connector never sends a token elsewhere (#88's origin check, tested in the kit).
- **A leaked read credential** used to change SAP: the read entry point passes only GET calls on
  its allow-list, the role `fcon.read` is refused at `/write`, and SAP's technical user behind it
  has display rights only (README, the owner's sandbox check). Test: the package's client refuses
  any method but GET and any path off the read list before sending.
- **A flow's code** reaching another SAP API: streams take no path from the flow; the connector's
  allow-list check refuses any path not on the read list (inner test).
- **A forged price push**: the hub verifies the webhook's HMAC before storing (#58); the event
  carries only a key, and the record is read from SAP. A key is quoted in `$filter` with quotes
  doubled, and a key of the wrong shape is refused (inner tests).
- **SAP's answers** are outside input: JSON parsed strictly, a page larger than the asked `$top`
  refused. Of a refusal, only SAP's own error message, cut to 300 characters, reaches a log or a
  reason (decision 5): it may name a key SAP was asked for, and no other record value is logged.
- **The client secret** stays in the worker (ADR 0044): the package's code is never given it, and
  no log, reason or self-check line holds a token or a secret.

Checklist (security-baseline): permissions (CPI roles, allow-lists, display-only user), input
(keys, SAP's JSON, sizes), secrets (sealed, worker-only), limits (the web client's 30 s timeout,
page size 200, retries by the hub's backoff), audit (#88 audits each sign-in) all apply; forms,
cookies, redirects and headers are untouched (no page changes).

## Undoing it

Nothing is written to the product's database. Removing the package from a flow package and the
iFlow from CPI undoes it; the simulator's new fields are additions its other scenarios ignore.
