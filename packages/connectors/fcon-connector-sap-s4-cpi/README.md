# fcon-connector-sap-s4-cpi

Feather Connect's connector for SAP S/4HANA through SAP Integration Suite (CPI), shown as
"Connector for SAP S/4HANA through SAP Integration Suite (CPI)": it reads products and selling
prices from SAP S/4HANA's standard APIs, and posts a store's sales into it as sales orders and
goods movements, through one integration flow (an iFlow) in your SAP Integration Suite (issues
#124 and #154, R13.8, ADR 0047). A flow package binds it through the `fcon.connectors` entry
point (ADR 0041).

**Support level: alpha.** It is built and tested against a simulated SAP S/4HANA behind a
simulated iFlow; what it offers may still change.

## What it supports

Streams (the read side). The products are read by SAP's change time, `LastChangeDateTime`,
starting ten minutes before the last read stopped, so a change committed late in SAP is still
read; the first read lists them all by number, and goes on from the latest change time it saw.
SAP keeps no change time on a price, so the prices are read by the condition record's day count
instead (see [How prices are read](#how-prices-are-read)). Each stream can also be listed in
full, for a scheduled comparison that finds what SAP no longer holds, and read by key, for a
price SAP pushes.

| Stream | Key | The flow may set | Reads |
|---|---|---|---|
| `products` | `Product` | nothing | `API_PRODUCT_SRV`, `A_Product`, its related records expanded |
| `prices` | `PriceKey` | `sales_area`, such as `"1000/10"` (every sales area unless set) | `API_SLSPRICINGCONDITIONRECORD_SRV`, `A_SlsPrcgConditionRecord` of the connection's condition type, its validities expanded; a price by key from `A_SlsPrcgCndnRecdValidity` |

Records keep SAP's field names, so SAP's documentation says what each field is:

- **A product**: `Product`, `ProductType`, `BaseUnit`, `ProductGroup`, `LastChangeDateTime` (a
  time in UTC, empty for a product SAP has not changed since it was made), `ProductDescription`
  (its name in the connection's language, else empty),
  `Barcodes` (a list of `AlternativeUnit`, `ProductStandardID` and `IsMainGlobalTradeItemNumber`;
  SAP may mark a main one for each unit, so a route chooses, such as the main one whose
  `AlternativeUnit` is the product's `BaseUnit`), `SalesAreas` (a list of `SalesOrganization`,
  `DistributionChannel`, `ProductSalesStatus` and `IsMarkedForDeletion`) and `SalesTaxes` (a
  list of `Country`, `TaxCategory` and `TaxClassification`).
- **A price**: `PriceKey`, `Material`, `SalesOrganization`, `DistributionChannel`,
  `ConditionType`, `ConditionValidityStartDate` and `ConditionValidityEndDate` (days),
  `ConditionRateValue` (a decimal), `ConditionCurrency`, `ConditionQuantity` (a decimal, or
  empty) and `ConditionQuantityUnit`, the quantity the amount is for (349.00 per 100 PC),
  `ConditionIsDeleted` (SAP's deletion flag, as SAP gives it), `ConditionRecord` and
  `SpecialFor`: one price per validity of a condition record, the amount, quantity and flag from
  the condition record. Every price is read, however far in the past or future, special ones
  included: `SpecialFor` holds the validity's other filled key fields by SAP's names, such as
  `{"Customer": "4711"}` for a customer's price, `{"PriceListType": "02"}` for a price list's or
  `{"ConditionReleaseStatus": "A"}` for a blocked one, and is `{}` for the general price. Its key is
  `<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`, such as
  `FG-1001|1000|10|PPR0|2030-01-01`, then `|<Field>=<value>` for each field it is special for, in
  the names' order (`FG-1001|1000|10|PPR0|2030-01-01|Customer=4711`); in every part `%` is written
  `%25` and `|` `%7C`. It is the business key, since SAP gives a price a new condition record
  number when it is made again.

A read starts ten minutes before where the last one stopped, less the dataset's look-back
(`overlap`), which an operator may lengthen for a system that posts late.

A product SAP never changed since it was made has no change time, so a read from where the last
one stopped also asks for the products made since the day before then (`CreationDate`).

Reads page by key, 200 rows a page, never by position, so a row SAP adds or changes between pages
is neither skipped nor read twice. A read by change time that fills a page takes all the rows of
its last millisecond by key before it goes on, since SAP keeps times finer than it shows.

### How prices are read

A read from where the last one began asks SAP twice: the condition records whose
`NumberOfDaysSinceLastChange` is from 0 up to the whole days since then (less ten minutes), plus
one, and the condition records whose `CreationDate` is from the day before then. SAP counts days,
not times, in its own time zone, so each read reads whole days again, and the extra day covers a
time zone up to a day off UTC; the hub's fingerprints drop the prices that did not change. Both
queries page by the condition record's number (`ConditionRecord`), its whole key, so a condition
record's validities come together and none is skipped at a page's edge. The first read, and a
full list, ask every condition record of the condition type. Only the read's last block moves
the stream's position on, to the time the read began, so a long read the hub saves part way
starts again where it started, not past prices it never read. A sales area is kept after the read,
since SAP's OData can't filter a condition record by its validities' fields.

When the condition type, the language or the sales area a stream reads is changed, its next read
reads everything again, since what changed since the last one would miss the rest. The prices
read before the change stay in the dataset: only a full comparison would delete them.

The property names (`NumberOfDaysSinceLastChange`, `CreationDate`, `ConditionRateValue`,
`to_SlsPrcgCndnRecdValidity`) are those of SAP's standard API; confirm them against your
system's `$metadata` of `API_SLSPRICINGCONDITIONRECORD_SRV` before the first read. Testing the
connection does so, and names any it lacks.

```python
from datetime import timedelta

import fcon_sdk as fc
from fcon_connector_sap_s4_cpi import package as sap

products = fc.Dataset("products", sap.stream("products", connection="shop-erp"))
store_prices = fc.Dataset(
    "store-prices",
    fc.Slices(
        "store",
        [
            fc.Slice("north", source=sap.stream("prices", connection="shop-erp", sales_area="1000/10")),
            fc.Slice("south", source=sap.stream("prices", connection="shop-erp", sales_area="2000/10")),
        ],
    ),
    key="PriceKey",  # a table of slices names its key and change, as the stream's
    change=fc.Cursor("NumberOfDaysSinceLastChange", overlap=timedelta(minutes=10)),
)
```

A price SAP pushes to the hub's webhook receiver names its key; the hub reads that price at once
(#58). SAP pushes no deletes: compare the prices and products in full on a schedule to find what
SAP no longer holds.

## Posting sales (the write side)

Operations. Each sale a flow routes to them is posted once into SAP through the iFlow's write
entry point, as SAP's own document, with SAP's standard released APIs:

| Operation | Posts | SAP's number, the delivery's destination id | The sale's id goes in |
|---|---|---|---|
| `sales_orders` | `API_SALES_ORDER_SRV`, `A_SalesOrder` with its items (`to_Item`) | the sales order, `1000000001` | `PurchaseOrderByCustomer` (35 characters) |
| `goods_movements` | `API_MATERIAL_DOCUMENT_SRV`, `A_MaterialDocumentHeader` with its items (`to_MaterialDocumentItem`) | the material document's year and number, `2026/4900000001` | `ReferenceDocument` (16 characters) |

A record is the document in SAP's own field names: the header's fields, and its items as a list
under the items' navigation, each item a JSON object; SAP's documentation says what each field is.
The flow's route transform maps a sale to it, since the order type, the sales organisation, the
sold-to party, the plant, the storage location and the movement type are your own set-up. To keep
the price charged at the till, give each sales order item its pricing condition under
`to_PricingElement`, so SAP's price list does not replace it:

```python
def to_sales_order(sale: dict[str, object]) -> dict[str, object]:
    """A sale of the store as a sales order (a route transform's work: your order type and sales area)."""
    return {
        "SalesOrderType": "OR",
        "SalesOrganization": "1010",
        "DistributionChannel": "10",
        "OrganizationDivision": "00",
        "SoldToParty": "10100001",
        "to_Item": [
            {
                "Material": "FG-1001",
                "RequestedQuantity": "2",
                "RequestedQuantityUnit": "PC",
                "to_PricingElement": [
                    {"ConditionType": "PPR0", "ConditionRateValue": "340.00", "ConditionCurrency": "INR"}
                ],
            }
        ],
    }


def to_goods_movement(sale: dict[str, object]) -> dict[str, object]:
    """The same sale as a goods issue from the store's storage location."""
    return {
        "GoodsMovementCode": "03",
        "to_MaterialDocumentItem": [
            {
                "Material": "FG-1001",
                "Plant": "1010",
                "StorageLocation": "101A",
                "GoodsMovementType": "251",
                "QuantityInEntryUnit": "2",
                "EntryUnit": "PC",
            }
        ],
    }
```

A return is a sale of its own to the same operations, with a returns order type and the reverse
movement type (252); leave out of the goods movement the items that hold no stock.

**Posted once.** The connector sets the sale's reference to its id, the record's key (with
`#<n>` added for the pieces after the first, when a route transform splits a record), so SAP's
users find the sale by its number. When the hub says a sale may have reached SAP already (an
attempt cut short), the connector looks it up by that reference first ("search first") and keeps
the document it finds. Two documents found for one sale fail the block, naming both.

**What is refused**, as the delivery's outcome for that sale, the rest of the block posted:

- before calling SAP, a record that is not an object, has no items or more than 1000, sets the
  reference itself, or a sale whose id is longer than the reference holds ("SAP's reference
  document holds at most 16 characters: INV-0000000000001 has 17");
- a sale SAP turns down (400, 404, 409 or 422), with SAP's own message, cut to 300 characters;
- a sale already posted that changed, or was deleted: "posted as sales order 1000000001: change or
  cancel it in SAP". The hub never changes or deletes a posted document; the correction is made in
  SAP. The delete of a sale never posted is already current.

Any other refusal fails the block, with one reason, rather than refusing every sale one by one:
CPI's (its allow-list, its role), SAP's 403 (the write user lacks a right), any other status.

**SAP's security token.** SAP asks for a token before any change. The connector fetches it once
for each block of an operation (a GET of the documents with `$top=0` and `X-CSRF-Token: Fetch`)
and sends it, and SAP's session cookies, with each post of the block; it keeps them for that block
only, never stores or logs them. A token SAP refuses is fetched once more and that post sent once
more; refused again, the block fails: "SAP refused the security token for posting the sales
orders, after fetching it again".

```python
sales_orders = sap.operation("sales_orders", connection="shop-erp")
goods_movements = sap.operation("goods_movements", connection="shop-erp")
```

Each block logs its start and its correlation id, which the iFlow keeps as the CPI message's
application id. No token, cookie, secret or value of a record is ever in a log line or a reason.

## The connection

Each side is set apart, the read side for the streams and the write side for the operations:
`base_url`, `token_url`, `client_id`, the secret `client_secret`, `language` (`EN` unless set) and
`condition_type` (`PPR0` unless set). The write side uses only the first four.

- `base_url` is your CPI runtime's address, such as
  `https://<tenant>.it-cpi<region>.cfapps.<landscape>.hana.ondemand.com`. The connector adds the
  iFlow's entry point (`/http/fcon/read`, `/http/fcon/write`) itself, so a side can't be pointed at
  the other's.
- `token_url`, `client_id` and `client_secret` are the client details of the CPI service key of
  the side's technical user below; `token_url` is the key's `tokenurl` (ending `/oauth/token`). The
  hub signs in with client credentials and sends the access token only to `base_url` (ADR 0044);
  the package's code never sees the secret.
- The write side's `client_id` and `client_secret` may be left empty: the write side then signs in
  with the read side's client, its own token still its own. The connection's page shows them as
  the read side's, and its write side's Sign-in line says "same client as the read side". The read
  side's client secret is used only while the write side's `token_url` and `base_url` are the read
  side's: at other addresses the write side's client secret shows as not set. Set the write side's
  own to give it a client of its own; Clear on the page (or `fcon connections clear-secret`) goes
  back to the read side's.
- `language` is the language a product's name is read in, as SAP spells it (`EN`, `DE`).
- `condition_type` is the selling prices' condition type.

Testing the connection reads the iFlow's account of itself, `_info`: it fails when the iFlow's
version is older than the one this package needs, or of another major version, and names each
call of the package that the iFlow's allow-list lacks. It then reads each API's metadata, which
changes nothing, and names every entity set, navigation and property the package reads that the
metadata lacks (such as "SAP's API_SLSPRICINGCONDITIONRECORD_SRV lacks
A_SlsPrcgConditionRecord.NumberOfDaysSinceLastChange, which this package reads": a release may not have the day count),
then reads the first page of each stream. On the write side, after the version and the write
allow-list, it fetches SAP's security token on the sales orders and on the material documents,
which posts nothing; the operations have no test of their own.

Every call carries `X-Correlation-Id`, one new id per read, which the iFlow keeps as the
message's application id: search for it in CPI's message monitor to find a failed read. A refused
read says who refused it: "SAP Integration Suite refused reading the products, because its
allow-list does not let the call through", or "SAP refused reading the products: " with SAP's own
message. A client CPI does not let call the iFlow at all is told which role to give it: "SAP
Integration Suite refused reading the products: the client may not call the iFlow's read entry
point, give it the role fcon.read". Any other refusal gives its status alone, such as "it answered
400": the full answer is in CPI's message monitor.

## The CPI setup

The iFlow passes each call on to SAP's standard APIs unchanged and refuses any call off its
allow-list. It has two entry points, each with its own allow-list and role: `/http/fcon/read/*`
(role `fcon.read`) and `/http/fcon/write/*` (role `fcon.write`). The write entry point lets
through only the GET and the POST of `A_SalesOrder` and `A_MaterialDocumentHeader` (the token
fetch, the search by reference, the post), passes SAP's security token, session cookies and
`Location` both ways, and calls SAP as a user of its own. When SAP S/4HANA can't be reached (the Cloud Connector, the network), the iFlow
answers 502, or 504 when SAP did not answer in time, marked as its own answer.

1. **Build the archive** with the version of this package your flows use:

   ```
   uv run python -m fcon_connector_sap_s4_cpi.iflow fcon-iflow.zip
   ```

   Its read and write allow-lists hold exactly the calls the package makes (their source is
   `fcon_connector_sap_s4_cpi/allow_list.toml`).
2. **Import it** into a package of your SAP Integration Suite (Design, Integrations and APIs,
   Import), and configure its parameters: `S4_VIRTUAL_HOST` and `S4_VIRTUAL_PORT` (SAP
   S/4HANA's virtual host and port in your Cloud Connector), `CLOUD_CONNECTOR_LOCATION_ID` (empty
   for the subaccount's only Cloud Connector), `S4_CREDENTIAL` and `S4_WRITE_CREDENTIAL` (the user
   credentials below, `FCON_S4_READ` and `FCON_S4_WRITE` unless you name others) and `SAP_CLIENT`. Leave `IFLOW_VERSION`, `READ_ALLOW_LIST` and `WRITE_ALLOW_LIST` as the build set
   them. Deploy it.
3. **Two SAP users.** The read user, display only: a technical user in SAP S/4HANA with display
   rights on `API_PRODUCT_SRV` and `API_SLSPRICINGCONDITIONRECORD_SRV`, nothing more, deployed in
   CPI as the user credential `S4_CREDENTIAL` names; every read reaches SAP as this user. The
   write user: another technical user with the rights to create and display sales orders
   (`API_SALES_ORDER_SRV`) and material documents (`API_MATERIAL_DOCUMENT_SRV`), nothing more,
   deployed as the user credential `S4_WRITE_CREDENTIAL` names; every posting reaches SAP as this
   user. SAP must keep a session on one application server for the token to be accepted (sticky
   sessions behind a load balancer).
4. **One CPI technical user with the role `fcon.read`**: first create the custom roles `fcon.read`
   and `fcon.write` (Monitor, Integrations and APIs, User Roles), which a new tenant does not have.
   Create a service instance of Process Integration Runtime (plan `integration-flow`) with the
   grant type client credentials, and a service key of it. Its `clientid`, `clientsecret` and
   `tokenurl` are the read side's `client_id`, `client_secret` and `token_url`. One client serves
   both sides by default: give it the roles `fcon.read` and `fcon.write`, and leave the write
   side's `client_id` and `client_secret` empty; each entry point's role and allow-list keep a
   read from posting. **For a client of the write side's own**, give the first `fcon.read` alone,
   and make a second the same way with `fcon.write` alone: its key's details are the write side's.
5. **Test the connection** in Feather Connect.

A new version of this package that changes its calls comes with a new iFlow version: build and
import its archive again, and the connection's test says so until you do.

## Limits

- Posts only: a posted document is never changed or reversed by the hub (#216); no PATCH,
  `If-Match` or `$batch` (#217).
- One document per sale per operation, posted one call each; a block's token is fetched once.
- Prices are found changed by the day, not the minute: each read reads again every price changed
  or made on the days since the last read began, and one day more.
- One condition type per connection; set a second connection for another.
- Scale prices are not read as scales: a price's amount is its condition record's rate, the one
  that applies where no scale level does.
- A key field counts as filled when it is a text neither empty nor three zeros or more (SAP's empty number), or a
  zero in a field SAP keeps as a number, such as `SalesDocumentItem`;
  this rule is still to be confirmed against real data.
- Plants, storage locations and valuation are not read (R13.19).
- Products are read as one slice; splitting them by a hash of their number waits for #164.
- A pushed key is fetched with a call of its own: when SAP takes longer than 0.3 s a call, lower
  the dataset's `fetch-batch-size` (100) or raise its `fetch-time-limit` (30 s).
- A first read, or one after a changed condition type, language or sales area, starts over when it
  passes the worker's `FCON_WORKER_READ_TIME_LIMIT` (an hour): at 2 s a page of 200, raise it for
  more than 300,000 records.
- SAP pushes no deletes: a full comparison on a schedule finds what SAP no longer holds.
- The iFlow is checked by its tests here and imported once into a CPI sandbox; this package does
  not ship the iFlow's deployment.

SAP, SAP S/4HANA and SAP Integration Suite are trademarks or registered trademarks of SAP SE in
Germany and other countries. Feather Connect is not affiliated with, certified or endorsed by SAP SE.
