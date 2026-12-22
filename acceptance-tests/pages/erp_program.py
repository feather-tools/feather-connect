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
"""

import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from playwright.sync_api import Error as PlaywrightError

ADDRESS = "/systems/erp-1/"
TOKEN_PATH = ADDRESS + "oauth/token"
READ_IFLOW = ADDRESS + "http/fcon/read/"
WRITE_IFLOW = ADDRESS + "http/fcon/write/"
PRODUCTS = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
PRICES = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity"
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
JSON = "application/json"
PLAIN_TEXT = "text/plain"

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
# The sales area and customer every sales order of these scenarios is for (the ERP's usual examples).
SALES_AREA = {"SalesOrderType": "OR", "SalesOrganization": "1010", "DistributionChannel": "10",
              "OrganizationDivision": "00", "SoldToParty": "10100001"}  # fmt: skip
NO_END = date(9999, 12, 31)
ODATA_DATE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/")

OK, CREATED, NO_CONTENT, BAD_REQUEST = 200, 201, 204, 400
UNAUTHORIZED, FORBIDDEN, PRECONDITION_FAILED, SERVER_ERROR = 401, 403, 412, 500
CALL_TIMEOUT_MS = 15_000  # no slow call is on in these scenarios: an answer comes at once


def odata_date(value):
    """The day an OData V2 date ("/Date(1893456000000)/") names, in UTC; None when it is not one."""
    found = ODATA_DATE.fullmatch(value or "") if isinstance(value, str) else None
    if found is None:
        return None
    return datetime.fromtimestamp(int(found.group(1)) / 1000, tz=UTC).date()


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


class ErpProgram:
    """A program calling ERP 1 on the scenario's simulator; keeps its
    sign-in, its security token, the price it read and its last answer.
    """

    def __init__(self, simulator):
        self.simulator = simulator
        self.access_token = None
        self.security_token = None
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
        return answer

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

    def post_sales_order(self, lines, ordered_as, with_token=True):
        """Posts a sales order through the write iFlow: one item per (quantity, unit, product)
        of `lines`, ordered as `ordered_as`, sending its security token when `with_token`.
        """
        items = [{MATERIAL: product, ORDERED_QUANTITY: str(quantity), ORDERED_UNIT: unit}
                 for quantity, unit, product in lines]  # fmt: skip
        body = {**SALES_AREA, ORDERED_AS: ordered_as, ORDER_ITEMS: items}
        return self._post(SALES_ORDERS, body, with_token)

    def post_goods_issue(self, quantity, unit, product, where, movement_type):
        """Posts a goods issue of `quantity` `unit` of `product` from `where` (plant, storage
        location) with `movement_type`, dated today, through the write iFlow with its security token.
        """
        plant, location = where
        item = {MATERIAL: product, PLANT: plant, STORAGE_LOCATION: location, MOVEMENT_TYPE: movement_type,
                MOVED_QUANTITY: str(quantity), MOVED_UNIT: unit}  # fmt: skip
        body = {"GoodsMovementCode": GOODS_ISSUE, "PostingDate": odata_date_of(datetime.now(UTC).date()),
                DOCUMENT_ITEMS: [item]}  # fmt: skip
        return self._post(MATERIAL_DOCUMENTS, body, with_token=True)

    def _post(self, path, body, with_token):
        """Posts `body` as JSON to the entity set at `path` through the write iFlow."""
        headers = {"Content-Type": JSON}
        if with_token:
            if self.security_token is None:
                raise RuntimeError("the program has fetched no security token")
            headers[CSRF_HEADER] = self.security_token
        return self._call("POST", WRITE_IFLOW + path, headers=headers, data=json.dumps(body))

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


def _one_price(record):
    """The ERP path of one price, by its condition record."""
    return "%s(%s)" % (PRICES, _key(record))
