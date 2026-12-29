"""A program that uses the simulated ERP 1 at its own address,
as the hub's ERP connector would: it signs in, fetches a security token (the ERP's
CSRF token), reads products and prices through the read iFlow (all, one, or
those changed since a time), changes a price through the write iFlow with the
token and the version (ETag) it read, and names its source in X-Fcon-Source.
Every address, header, field and status it relies on lives here (the build
contract of openspec/changes/erp-simulator, design decisions 1, 2, 4
and 5, and /work/briefs/132-qa-binding.md); the steps only ask questions.

Under the system's address /systems/erp-1/:

- `POST oauth/token`, form `grant_type=client_credentials`, basic auth with any client id and
  secret: 200 `{"access_token", "token_type": "bearer", "expires_in"}`.
- `GET http/fcon/read/<ERP path>` with `Authorization: Bearer <token>`: OData V2 JSON, a list as
  `{"d": {"results": [...]}}`, one entity as `{"d": {...}}` with its version in the `ETag`
  header. Without a sign-in: 401.
- `GET http/fcon/write/<ERP path>` with `X-CSRF-Token: Fetch`: the token in the `X-CSRF-Token`
  header (while the fetch fails: 500 and no token).
- `PATCH http/fcon/write/<the ERP path to one price>` with `If-Match`, `X-CSRF-Token` and a JSON
  body: 204; no or a wrong token: 403 with `X-CSRF-Token: Required`; a stale version: 412.
- `POST http/fcon/write/<the ERP path to sales orders or material documents>` with
  `X-CSRF-Token` and the document with its items in one JSON body (a deep insert): 201 with the
  document as one entity, its items in `to_Item.results` (`to_MaterialDocumentItem.results`);
  a material ERP 1 does not hold: 400 with the ERP's error object (design decision 10).
- `GET http/fcon/read/<ERP path to one document>?$expand=to_Item` (or
  `to_MaterialDocumentItem`): the document with its items; a material document's key names its
  year and its number.
- A path off the allow-list: 403 in the integration layer's plain-text answer.
- Each entity read carries its own link, `__metadata.uri`: the full address of its read alone.

What the SAP S4 CPI connector's postings need of it (openspec/changes/sap-s4-cpi-writes, design
decision 9):

- The security token's fetch sets a session cookie (`SAP_SESSIONID_ERP1_100`), which the program
  sends back with its postings in `Cookie`.
- A sales order item takes its pricing conditions under `to_PricingElement`
  (`ConditionType`, `ConditionRateValue`, `ConditionCurrency`), served with the item by
  `$expand=to_Item/to_PricingElement`.
- A goods movement takes its `ReferenceDocument`.
- Through the write iFlow, `$filter=PurchaseOrderByCustomer eq '<reference>'` on the sales orders
  and `$filter=ReferenceDocument eq '<reference>'` on the material documents.
- While the answer is lost after posting, the document is made and the integration layer answers
  504, as when the ERP did not answer in time.

What the SAP S4 CPI connector needs of it (openspec/changes/connector-sap-s4-cpi, design
decision 10):

- `GET http/fcon/read/<ERP path to one product>?$expand=to_Description,to_SalesDelivery,
  to_SalesTax,to_ProductUnitsOfMeasure/to_InternationalArticleNumber`: the product with its
  related records, each a list in `results` (the barcodes nested under each unit of measure).
  The tax classifications are `to_ProductSalesTax`, as in SAP's API (`to_SalesTax` is refused).
- The prices' condition records, `API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord`,
  which the SAP S4 CPI connector reads its prices from (with their validities expanded).
- Each price names its `SalesOrganization` and `DistributionChannel`.
- `$filter=Product gt 'FG-1003'&$orderby=Product`: the entries after a key, in that order.
- `GET http/fcon/<iflow>/_info`: `{"version", "entry_point", "allow_list": ["GET <path>", ...]}`.
- Every answer says who gave it in `X-Fcon-Source`: `cpi` (the integration layer) or `sap` (the
  ERP, its refusals included).
"""

import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from playwright.sync_api import Error as PlaywrightError

ADDRESS = "/systems/erp-1/"
TOKEN_PATH = ADDRESS + "oauth/token"
READ_IFLOW = ADDRESS + "http/fcon/read/"
WRITE_IFLOW = ADDRESS + "http/fcon/write/"
PRODUCTS = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
PRICES = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity"
PRICE_RECORDS = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord"
SALES_ORDERS = "sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder"
MATERIAL_DOCUMENTS = "sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader"
# An API no iFlow lets through (its allow-list holds products, prices and the two postings).
BUSINESS_PARTNERS = "sap/opu/odata/sap/API_BUSINESS_PARTNER/A_BusinessPartner"

# Any client id and secret sign in (design decision 5); these say who calls in the call log.
CLIENT_ID, CLIENT_SECRET = "fcon-acceptance", "any-secret"
SOURCE_HEADER = "X-Fcon-Source"
DEFAULT_SOURCE = "acceptance-test"  # every call names a source, as the hub's calls all do
CSRF_HEADER = "X-CSRF-Token"
CSRF_FETCH = "Fetch"
CSRF_REQUIRED = "Required"
CSRF_REFUSED_MESSAGE = "CSRF token validation failed"
SESSION_COOKIE = "SAP_SESSIONID_ERP1_100"  # the session a token's fetch comes with (design decision 9)
SET_COOKIE, COOKIE = "Set-Cookie", "Cookie"
JSON = "application/json"
PLAIN_TEXT = "text/plain"

# A product's details, as SAP's related records (design decision 10).
DETAILS = ("to_Description", "to_SalesDelivery", "to_ProductSalesTax", "to_ProductUnitsOfMeasure",
           "to_ProductUnitsOfMeasure/to_InternationalArticleNumber")  # fmt: skip
NAMES, SALES_AREAS, TAXES, UNITS, BARCODES = DETAILS[0], DETAILS[1], DETAILS[2], DETAILS[3], "to_InternationalArticleNumber"
LANGUAGE, ENGLISH = "Language", "EN"
SALES_ORG, CHANNEL, SALES_STATUS = "ProductSalesOrg", "ProductDistributionChnl", "ProductSalesStatus"
TAX_CLASS, BARCODE = "TaxClassification", "ProductStandardID"
# A price's sales area (design decision 10).
PRICE_SALES_ORG, PRICE_CHANNEL = "SalesOrganization", "DistributionChannel"
# An iFlow describing itself, and who gave an answer.
READ_ENTRY, WRITE_ENTRY = "read", "write"
INFO = "_info"
VERSION, ALLOW_LIST = "version", "allow_list"
FROM_CPI, FROM_SAP = "cpi", "sap"  # X-Fcon-Source on an answer
READ_CALL = "GET %s"  # an entry of an iFlow's allow-list, by its ERP path
NO_AUTHORIZATION = "No authorization for API_PRODUCT_SRV"  # the ERP refusing the products

# The OData V2 fields read (design decision 2).
PRODUCT, DESCRIPTION = "Product", "ProductDescription"
RECORD, MATERIAL, AMOUNT, CURRENCY = "ConditionRecord", "Material", "ConditionRateValue", "ConditionCurrency"
VALID_FROM, VALID_TO = "ConditionValidityStartDate", "ConditionValidityEndDate"
RUPEES = "INR"
# A sales order and a material document, as posted and as read (design decision 10).
SALES_ORDER, ORDER_ITEM, ORDERED_AS = "SalesOrder", "SalesOrderItem", "PurchaseOrderByCustomer"
ORDER_ITEMS, ORDERED_QUANTITY, ORDERED_UNIT = "to_Item", "RequestedQuantity", "RequestedQuantityUnit"
MATERIAL_DOCUMENT, DOCUMENT_YEAR, DOCUMENT_ITEM = "MaterialDocument", "MaterialDocumentYear", "MaterialDocumentItem"
DOCUMENT_ITEMS, MOVED_QUANTITY, MOVED_UNIT = "to_MaterialDocumentItem", "QuantityInEntryUnit", "EntryUnit"
MOVEMENT_TYPE, PLANT, STORAGE_LOCATION = "GoodsMovementType", "Plant", "StorageLocation"
GOODS_ISSUE = "03"  # the ERP's goods movement code for a goods issue
GOODS_MOVEMENT_CODE, POSTING_DATE, REFERENCE_DOCUMENT = "GoodsMovementCode", "PostingDate", "ReferenceDocument"
# An item's pricing conditions (writes' design decision 9).
PRICING, CONDITION_TYPE = "to_PricingElement", "ConditionType"
ITEMS_AND_PRICES = ORDER_ITEMS + "/" + PRICING  # the `$expand` of a sales order's items with their prices
DEFAULT_PLACE = ("1010", "101A")  # the plant and storage location a goods issue the words place nowhere is from
DEFAULT_MOVEMENT_TYPE = "251"  # a sale's goods issue
# The sales area and customer every sales order of these scenarios is for (the ERP's usual examples).
SALES_AREA = {"SalesOrderType": "OR", "SalesOrganization": "1010", "DistributionChannel": "10",
              "OrganizationDivision": "00", "SoldToParty": "10100001"}  # fmt: skip
NO_END = date(9999, 12, 31)
ODATA_DATE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/")

OK, CREATED, NO_CONTENT, BAD_REQUEST = 200, 201, 204, 400
UNAUTHORIZED, FORBIDDEN, PRECONDITION_FAILED, SERVER_ERROR = 401, 403, 412, 500
GATEWAY_TIMEOUT = 504  # the integration layer, when the ERP did not answer in time
CALL_TIMEOUT_MS = 15_000  # no slow call is on in these scenarios: an answer comes at once


def odata_date(value):
    """The day an OData V2 date ("/Date(1893456000000)/") names, in UTC; None when it is not one."""
    found = ODATA_DATE.fullmatch(value or "") if isinstance(value, str) else None
    if found is None:
        return None
    # Counted from the epoch rather than by fromtimestamp, which Windows refuses past the year 3000 (9999-12-31).
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(found.group(1)))).date()


def amount_of(value):
    """An OData decimal ("349.00", or a number) as a Decimal; None when it is not one."""
    try:
        return Decimal(str(value))
    except InvalidOperation, ValueError:
        return None


def odata_date_of(day):
    """A day as OData V2 sends an `Edm.DateTime`: "/Date(<ms>)/" at midnight UTC."""
    return "/Date(%d)/" % (datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)


def filter_changed_since(moment):
    """The `$filter` value for "changed after `moment`", to the whole second, in UTC."""
    return "LastChangeDateTime gt datetimeoffset'%s'" % moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Answer:
    """One answer the program got: its status, headers (names in lower case) and
    body, or no answer at all (the connection failed).
    """

    status: int | None  # None: no answer
    headers: dict
    body: str

    def json(self):
        """The body as JSON, or None when it is not JSON."""
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    def results(self):
        """The entities of an OData V2 list (`d.results`), or [] when it is not one."""
        value = self.json()
        if isinstance(value, dict) and isinstance(value.get("d"), dict):
            results = value["d"].get("results")
            return results if isinstance(results, list) else []
        return []

    def entity(self):
        """The one entity of an OData V2 answer (`d`), or None when it is not one."""
        value = self.json()
        if isinstance(value, dict) and isinstance(value.get("d"), dict) and "results" not in value["d"]:
            return value["d"]
        return None

    def error_message(self):
        """The text of the ERP's error object (`error.message.value`), or None when it is not one."""
        value = self.json()
        error = value.get("error") if isinstance(value, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        return message.get("value") if isinstance(message, dict) else None

    def header(self, name):
        """The value of the header `name` (any case), or None when it was not answered."""
        return self.headers.get(name.lower())

    def mentions(self, text):
        """Whether `text` is anywhere in the body."""
        return text in self.body

    def __repr__(self):
        if self.status is None:
            return "no answer: %s" % self.body
        return "%d %s %s" % (
            self.status,
            {k: v for k, v in self.headers.items() if k.startswith("x-")},
            self.body[:400],
        )


@dataclass
class PriceRead:
    """A price the program read, with the version it was answered with."""

    record: str
    version: str | None


def _related(entity, navigation):
    """The related records an OData V2 entity holds under `navigation` (`{"results": [...]}`), or []."""
    value = (entity or {}).get(navigation)
    results = value.get("results") if isinstance(value, dict) else None
    return [one for one in results if isinstance(one, dict)] if isinstance(results, list) else []


@dataclass
class ProductDetails:
    """What a product read with its details holds: its names by language, its barcodes, its tax
    classifications and the sales status of each sales area it is sold in ("1000/10": "")."""

    names: dict
    barcodes: list
    tax_classes: list
    sales_areas: dict

    @classmethod
    def of(cls, entity):
        """The details of a product entity read with `$expand` of its related records."""
        names = {one.get(LANGUAGE): one.get(DESCRIPTION) for one in _related(entity, NAMES)}
        barcodes = [code.get(BARCODE) for unit in _related(entity, UNITS) for code in _related(unit, BARCODES)]
        taxes = [one.get(TAX_CLASS) for one in _related(entity, TAXES)]
        areas = {"%s/%s" % (one.get(SALES_ORG), one.get(CHANNEL)): one.get(SALES_STATUS) or ""
                 for one in _related(entity, SALES_AREAS)}  # fmt: skip
        return cls(names=names, barcodes=barcodes, tax_classes=taxes, sales_areas=areas)


def prices_by_sales_area(answer, product):
    """{(sales area "1000/10", amount as a Decimal), ...} of `product`'s prices a read of the prices answered."""
    return {("%s/%s" % (price.get(PRICE_SALES_ORG), price.get(PRICE_CHANNEL)), amount_of(price.get(AMOUNT)))
            for price in answer.results() if price.get(MATERIAL) == product}  # fmt: skip


class ErpProgram:
    """A program calling ERP 1 on the scenario's simulator; keeps its
    sign-in, its security token, the price it read and its last answer.
    """

    def __init__(self, simulator):
        self.simulator = simulator
        self.access_token = None
        self.security_token = None
        self.session = None  # the cookies the token's fetch set ("name=value; name=value"), sent back with postings
        self.price = None  # the PriceRead the program changes
        self.last = None  # the last Answer
        self.changed_since = None  # the time a test noted, for a read of changes

    # -- calls ---------------------------------------------------------------

    def _call(self, method, path, headers=None, form=None, data=None, source=DEFAULT_SOURCE):
        """Makes one call; keeps and returns its Answer."""
        sent = {"Accept": JSON, SOURCE_HEADER: source, **(headers or {})}
        if self.access_token and "Authorization" not in sent:
            sent["Authorization"] = "Bearer %s" % self.access_token
        options = {"method": method, "headers": sent, "timeout": CALL_TIMEOUT_MS}
        if form is not None:
            options["form"] = form
        if data is not None:
            options["data"] = data
        try:
            response = self.simulator.http().fetch(path, **options)
        except PlaywrightError as err:
            self.last = Answer(status=None, headers={}, body=str(err).splitlines()[0])
            return self.last
        headers = {name.lower(): value for name, value in response.headers.items()}
        self.last = Answer(status=response.status, headers=headers, body=response.text())
        return self.last

    def sign_in(self):
        """Signs in with client credentials and keeps the token, or fails the step."""
        basic = base64.b64encode(("%s:%s" % (CLIENT_ID, CLIENT_SECRET)).encode("ascii")).decode("ascii")
        answer = self._call(
            "POST", TOKEN_PATH, headers={"Authorization": "Basic %s" % basic},
            form={"grant_type": "client_credentials"},
        )  # fmt: skip
        body = answer.json() if answer.status == OK else None
        if not isinstance(body, dict) or not body.get("access_token"):
            raise AssertionError("the program could not sign in: %r" % answer)
        if str(body.get("token_type", "")).lower() != "bearer":
            raise AssertionError("expected a bearer token, the sign-in answered %r" % answer)
        self.access_token = body["access_token"]

    def try_to_sign_in(self):
        """Signs in with client credentials, keeping the token when one came and
        forgetting any earlier one when none did (a failure scenario may refuse the
        sign-in too). Returns the Answer.
        """
        self.access_token = None
        basic = base64.b64encode(("%s:%s" % (CLIENT_ID, CLIENT_SECRET)).encode("ascii")).decode("ascii")
        answer = self._call(
            "POST", TOKEN_PATH, headers={"Authorization": "Basic %s" % basic},
            form={"grant_type": "client_credentials"},
        )  # fmt: skip
        body = answer.json() if answer.status == OK else None
        if isinstance(body, dict) and body.get("access_token"):
            self.access_token = body["access_token"]
        return answer

    def read_prices_signing_in(self):
        """Signs in as it can, then reads every price through the read iFlow,
        with the token or, the sign-in failing, without one. Returns the read's Answer.
        """
        self.try_to_sign_in()
        return self.read_prices()

    def read_products_signing_in(self):
        """Signs in as it can, then reads every product through the read iFlow. Returns the read's Answer."""
        self.try_to_sign_in()
        return self.read_products()

    def fetch_security_token(self, record=None):
        """Fetches the security token through the write iFlow, on the price `record` (on the
        sales orders when None); keeps it when one came. Returns the Answer.
        """
        path = SALES_ORDERS + "?$top=1" if record is None else _one_price(record)
        answer = self._call("GET", WRITE_IFLOW + path, headers={CSRF_HEADER: CSRF_FETCH})
        token = answer.header(CSRF_HEADER)
        self.security_token = token if answer.status == OK and token and token != CSRF_REQUIRED else None
        self.session = session_of(answer.header(SET_COOKIE)) if self.security_token else None
        return answer

    def has_session_cookie(self):
        """Whether the token's fetch came with the ERP's session cookie."""
        return any(part.split("=", 1)[0] == SESSION_COOKIE for part in (self.session or "").split("; "))

    def read_products(self, source=DEFAULT_SOURCE):
        """Reads every product through the read iFlow."""
        return self._call("GET", READ_IFLOW + PRODUCTS + "?$format=json", source=source)

    def read_product(self, product, source=DEFAULT_SOURCE):
        """Reads one product through the read iFlow."""
        return self._call("GET", READ_IFLOW + "%s(%s)?$format=json" % (PRODUCTS, _key(product)), source=source)

    def follow_link_of(self, product):
        """Follows the link (`__metadata.uri`) the last read of the products gave `product`,
        as it was given; fails the step when that read holds no such product or link.
        """
        read = self.last
        found = [one for one in (read.results() if read else []) if one.get(PRODUCT) == product]
        link = ((found[0].get("__metadata") if found else None) or {}).get("uri")
        if not link:
            raise AssertionError("the products read hold no link to %s: %r" % (product, read))
        return self._call("GET", link)

    def read_product_with_details(self, product):
        """Reads one product through the read iFlow, with its related records (its details)."""
        query = "$expand=%s&$format=json" % ",".join(DETAILS)
        return self._call("GET", READ_IFLOW + "%s(%s)?%s" % (PRODUCTS, _key(product), query))

    def read_products_after(self, product):
        """Reads the products whose number comes after `product`, in the order of their numbers."""
        query = "$filter=%s&$orderby=%s&$format=json" % (quote("%s gt %s" % (PRODUCT, _key(product)), safe="'"), PRODUCT)
        return self._call("GET", READ_IFLOW + PRODUCTS + "?" + query)

    def ask_iflow_about_itself(self, entry=READ_ENTRY):
        """Asks the read (or write) iFlow about itself: its version and its allow-list."""
        return self._call("GET", ADDRESS + "http/fcon/%s/%s" % (entry, INFO))

    def read_prices(self):
        """Reads every price through the read iFlow."""
        return self._call("GET", READ_IFLOW + PRICES + "?$format=json")

    def read_prices_changed_since(self, moment):
        """Reads the prices changed after `moment` through the read iFlow, in one page of up to 100."""
        query = "$filter=%s&$top=100&$skip=0&$format=json" % quote(filter_changed_since(moment), safe="'")
        return self._call("GET", READ_IFLOW + PRICES + "?" + query)

    def read_price(self, record):
        """Reads one price through the read iFlow; its version is in the answer's ETag."""
        return self._call("GET", READ_IFLOW + _one_price(record) + "?$format=json")

    def read_business_partners(self):
        """Reads the business partners through the read iFlow (an API off its allow-list)."""
        return self._call("GET", READ_IFLOW + BUSINESS_PARTNERS + "?$format=json")

    def read_sales_orders(self):
        """Reads every sales order through the read iFlow."""
        return self._call("GET", READ_IFLOW + SALES_ORDERS + "?$format=json")

    def read_sales_order(self, number):
        """Reads one sales order with its items through the read iFlow."""
        path = "%s(%s)?$expand=%s&$format=json" % (SALES_ORDERS, _key(number), ORDER_ITEMS)
        return self._call("GET", READ_IFLOW + path)

    def read_material_document(self, year, number):
        """Reads one material document with its items through the read iFlow, by its year and number."""
        key = "%s=%s,%s=%s" % (DOCUMENT_YEAR, _key(year), MATERIAL_DOCUMENT, _key(number))
        path = "%s(%s)?$expand=%s&$format=json" % (MATERIAL_DOCUMENTS, key, DOCUMENT_ITEMS)
        return self._call("GET", READ_IFLOW + path)

    def post_sales_order(self, lines, ordered_as, with_token=True, price=None):
        """Posts a sales order through the write iFlow: one item per (quantity, unit, product)
        of `lines`, ordered as `ordered_as`, sending its security token when `with_token`; each item
        priced at `price`, (amount "340.00", condition type), in rupees, when one is given.
        """
        items = [{MATERIAL: product, ORDERED_QUANTITY: str(quantity), ORDERED_UNIT: unit}
                 for quantity, unit, product in lines]  # fmt: skip
        if price is not None:
            amount, condition = price
            for item in items:
                item[PRICING] = [{CONDITION_TYPE: condition, AMOUNT: amount, CURRENCY: RUPEES}]
        body = {**SALES_AREA, ORDERED_AS: ordered_as, ORDER_ITEMS: items}
        return self._post(SALES_ORDERS, body, with_token)

    def post_goods_issue(self, quantity, unit, product, where, movement_type, reference=None):  # noqa: PLR0913 - a goods issue's parts
        """Posts a goods issue of `quantity` `unit` of `product` from `where` (plant, storage
        location) with `movement_type`, dated today, through the write iFlow with its security token;
        with the reference document `reference` when one is given.
        """
        plant, location = where
        item = {MATERIAL: product, PLANT: plant, STORAGE_LOCATION: location, MOVEMENT_TYPE: movement_type,
                MOVED_QUANTITY: str(quantity), MOVED_UNIT: unit}  # fmt: skip
        body = {GOODS_MOVEMENT_CODE: GOODS_ISSUE, POSTING_DATE: odata_date_of(datetime.now(UTC).date()),
                DOCUMENT_ITEMS: [item]}  # fmt: skip
        if reference is not None:
            body[REFERENCE_DOCUMENT] = reference
        return self._post(MATERIAL_DOCUMENTS, body, with_token=True)

    def _post(self, path, body, with_token):
        """Posts `body` as JSON to the entity set at `path` through the write iFlow, with the token's session."""
        headers = {"Content-Type": JSON}
        if with_token:
            if self.security_token is None:
                raise RuntimeError("the program has fetched no security token")
            headers[CSRF_HEADER] = self.security_token
        if self.session:
            headers[COOKIE] = self.session
        return self._call("POST", WRITE_IFLOW + path, headers=headers, data=json.dumps(body))

    def posted_sales_order(self, number, lines, ordered_as):
        """Why a sales order for `lines`, ordered as `ordered_as`, was not posted as `number`, signing in and
        fetching a token first, if it was not (a test posting one as setup)."""
        self.sign_in()
        self.fetch_security_token()
        answer = self.post_sales_order(lines, ordered_as)
        order = answer.entity() if answer.status == CREATED else None
        if order is None or order.get(SALES_ORDER) != number:
            return "expected the new sales order %s (201), the test got %r" % (number, answer)
        return None

    def read_sales_orders_ordered_as(self, reference):
        """Reads the sales orders ordered under `reference` through the write iFlow."""
        return self._call("GET", WRITE_IFLOW + SALES_ORDERS + "?" + _filter_by(ORDERED_AS, reference))

    def read_material_documents_with_reference(self, reference):
        """Reads the material documents posted with the reference document `reference` through the write iFlow."""
        return self._call("GET", WRITE_IFLOW + MATERIAL_DOCUMENTS + "?" + _filter_by(REFERENCE_DOCUMENT, reference))

    def read_sales_order_with_prices(self, number):
        """Reads one sales order with its items and their pricing conditions through the read iFlow."""
        path = "%s(%s)?$expand=%s,%s&$format=json" % (SALES_ORDERS, _key(number), ORDER_ITEMS, ITEMS_AND_PRICES)
        return self._call("GET", READ_IFLOW + path)

    def change_price(self, amount, with_token=True):
        """Changes the price the program read to `amount` ("359.00") through the write
        iFlow, sending the version it read and, `with_token`, its security token.
        """
        if self.price is None:
            raise RuntimeError("the program has read no price to change")
        headers = {"Content-Type": JSON, "If-Match": self.price.version or ""}
        if with_token:
            if self.security_token is None:
                raise RuntimeError("the program has fetched no security token")
            headers[CSRF_HEADER] = self.security_token
        return self._call("PATCH", WRITE_IFLOW + _one_price(self.price.record), headers=headers,
                          data={AMOUNT: amount})  # fmt: skip

    # -- what the program learns ---------------------------------------------

    def price_record_of(self, product, amount):
        """The condition record of `product`'s price of `amount`, as a read of the prices shows it."""
        answer = self.read_prices()
        if answer.status != OK:
            raise AssertionError("the prices could not be read: %r" % answer)
        for price in answer.results():
            if price.get(MATERIAL) == product and amount_of(price.get(AMOUNT)) == Decimal(amount):
                return price[RECORD]
        raise AssertionError("no price of %s for %s among the prices read: %r" % (amount, product, answer))

    def read_price_with_version(self, product, amount):
        """Finds `product`'s price of `amount`, reads it alone and keeps it with its version."""
        record = self.price_record_of(product, amount)
        answer = self.read_price(record)
        if answer.status != OK or answer.entity() is None:
            raise AssertionError("the price %s could not be read: %r" % (record, answer))
        version = answer.header("ETag")
        if not version:
            raise AssertionError("the price %s was read without its version (ETag): %r" % (record, answer))
        self.price = PriceRead(record=record, version=version)
        return self.price


def _key(text):
    """An OData key literal: 'FG-1001', its quotes doubled."""
    return "'%s'" % text.replace("'", "''")


def _filter_by(field, value):
    """The query of the entries whose `field` is `value`: "$filter=ReferenceDocument eq 'INV-000001'&$format=json"."""
    return "$filter=%s&$format=json" % quote("%s eq %s" % (field, _key(value)), safe="'")


def session_of(set_cookie):
    """The cookies a `Set-Cookie` answer sets, as a `Cookie` header sends them back: "name=value; name=value".

    Several cookies come in one header joined by line breaks (as Playwright gives them); of each,
    the part before its first `;` is kept.
    """
    parts = [line.split(";", 1)[0].strip() for line in (set_cookie or "").splitlines()]
    return "; ".join(part for part in parts if "=" in part) or None


def pricing_of(item):
    """An item's pricing conditions, (condition type, amount as a Decimal, currency) each, as a read served them."""
    value = (item or {}).get(PRICING)
    results = value.get("results") if isinstance(value, dict) else value
    return [(one.get(CONDITION_TYPE), amount_of(one.get(AMOUNT)), one.get(CURRENCY))
            for one in results if isinstance(one, dict)] if isinstance(results, list) else []  # fmt: skip


def _one_price(record):
    """The ERP path of one price, by its condition record."""
    return "%s(%s)" % (PRICES, _key(record))
