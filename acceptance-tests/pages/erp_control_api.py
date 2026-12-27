"""The simulator's control API, as a test drives the simulated ERP 1
through it: the system to run, the hub's address it pushes to, its prices
changed directly, its own failure scenarios, rounds of automatic changes, and
what it shows of the events it sent and the calls it answered. Every route,
body, setting and name lives here (the build contract of
openspec/changes/erp-simulator, design decisions 3, 5, 7 and 8, and
/work/briefs/132-qa-binding.md); the steps only say what a test does.

Routes, under /api/systems/erp-1 (the kit's control API, simulator/README.md):
`GET` (its whole state: `serves.products`, `serves.prices`, entries in the kit's form, decimals as
"349.00", dates as "2026-01-01"), `PUT mode`, `POST automatic/rounds`, `PUT scenarios/<scenario>`, `POST entries/products` and
`DELETE entries/products/<product>`,
`PUT entries/prices/<condition record>`, `GET events` (`{"events": [{"at", "event", "key",
"answer"}]}`, newest first) and `GET calls` (each call with `"headers": {"X-Fcon-Source": ...}`).
The whole state also holds the sales orders and material documents posted (`serves.sales-orders`,
`serves.material-documents`) and their items, as what ERP 1 was sent (`received.sales-order-items`,
`received.material-document-items`; design decision 10).

For the SAP S4 CPI connector (openspec/changes/connector-sap-s4-cpi, design decision 10): ERP 1
started with the webhook secret it signs its pushes with (`FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET`,
the value the scenarios also set in the hub), the failure scenarios "old iFlow" and "ERP refusing
the products", a product renamed or deleted (`PUT`/`DELETE entries/products/<number>`), a price
deleted (`DELETE entries/prices/<condition record>`), a price found by its sales area, and the
key a push names a price by: `<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`.

For the SAP S4 CPI connector's postings (openspec/changes/sap-s4-cpi-writes, design decision 9): the
failure scenarios "answer lost after posting" (`answer-lost`) and "security token expires once"
(`csrf-token-expired-once`), each switching itself off once it has acted; what ERP 1 holds of the
sales orders by their `PurchaseOrderByCustomer` and the material documents by their
`ReferenceDocument`, with the items it was sent; and the calls of a posting in its call log: a
token fetched (a GET through the write iFlow of the entity set) before each POST.
"""

import time
from datetime import datetime
from decimal import Decimal
from urllib.parse import quote, unquote, urlsplit

SYSTEM = "erp-1"
TITLE = "ERP 1"
SYSTEMS_SETTING = "FCON_SIMULATOR_SYSTEMS"
WEBHOOK_SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_URL"
WEBHOOK_SECRET_SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_SECRET"
WEBHOOK_SECRET = "whsec-erp-1-acceptance-0001"  # what ERP 1 signs its pushes with, and the hub checks them with

SYSTEM_PATH = "/api/systems/%s" % SYSTEM
MODE_PATH = SYSTEM_PATH + "/mode"
ROUNDS_PATH = SYSTEM_PATH + "/automatic/rounds"
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
PRICE_PATH = SYSTEM_PATH + "/entries/prices/%s"
ENTRIES_PATH = SYSTEM_PATH + "/entries/%s"
ENTRY_PATH = ENTRIES_PATH + "/%s"
EVENTS_PATH = SYSTEM_PATH + "/events"
CALLS_PATH = SYSTEM_PATH + "/calls"

PRODUCTS, PRICES = "products", "prices"
SALES_ORDERS, SALES_ORDER_ITEMS = "sales-orders", "sales-order-items"
MATERIAL_DOCUMENTS, MATERIAL_DOCUMENT_ITEMS = "material-documents", "material-document-items"
PRODUCT, DESCRIPTION = "Product", "ProductDescription"
RECORD, MATERIAL, AMOUNT = "ConditionRecord", "Material", "ConditionRateValue"
SALES_ORG, CHANNEL, CONDITION_TYPE = "SalesOrganization", "DistributionChannel", "ConditionType"
VALID_FROM, VALID_TO = "ConditionValidityStartDate", "ConditionValidityEndDate"
CURRENCY, CUSTOMER = "ConditionCurrency", "Customer"  # a customer's own price names it; the general one does not
TOKEN_PATH_END = "oauth/token"  # a sign-in's path, under ERP 1's address
READ_IFLOW_PATH = "http/fcon/read/"  # a read's path, under ERP 1's address, before the ERP path
WRITE_IFLOW_PATH = "http/fcon/write/"  # a posting's path, and its token's fetch, under ERP 1's address
KEY_SEPARATOR = "|"  # between the parts of the key a push names a price by
# A push, as the hub's webhook receiver takes it: {"id", "key", "time", "source", "type"}.
PUSH_ID, PUSH_KEY, PUSH_TIME, PUSH_SOURCE, PUSH_TYPE = "id", "key", "time", "source", "type"
ERP_SOURCE = "erp-1"  # how ERP 1 marks what it pushes, in the event and in X-Fcon-Source
# The fields of a product a test adds beside its number and description: those of the starting set's.
NEW_PRODUCT = {
    "ProductType": "FERT",
    "BaseUnit": "PC",
    "ProductGroup": "COFFEE",
    "GlobalTradeItemNumber": "8900000010066",
    "SalesAreas": "1000/10",
    "TaxClassification": "1",
}
PRICE_CHANGED = "price.changed"
SOURCE_HEADER = "X-Fcon-Source"

# The system's own failure scenarios by the spec's words, and their names in the API.
SCENARIOS = {
    "failed calls": "failed-call",  # one every simulated system has
    "the security token expiring": "csrf-token-expired",
    "the security token fetch failing": "csrf-fetch-failed",
    "the allow-list refusing every call": "allow-list-refused",
    "the old iFlow": "old-iflow",
    "the ERP refusing the products": "erp-refuses-products",
    "the answer lost after posting": "answer-lost",
    "the security token expiring once": "csrf-token-expired-once",
}
# A sales order and a material document as ERP 1 holds them, and their items as it was sent them.
SALES_ORDER, ORDERED_AS = "SalesOrder", "PurchaseOrderByCustomer"
ORDERED_QUANTITY, ORDERED_UNIT = "RequestedQuantity", "RequestedQuantityUnit"
MATERIAL_DOCUMENT, DOCUMENT_YEAR, REFERENCE_DOCUMENT = "MaterialDocument", "MaterialDocumentYear", "ReferenceDocument"
GOODS_MOVEMENT_CODE, GOODS_ISSUE = "GoodsMovementCode", "03"
MOVED_QUANTITY, MOVED_UNIT = "QuantityInEntryUnit", "EntryUnit"
PLANT, STORAGE_LOCATION, MOVEMENT_TYPE = "Plant", "StorageLocation", "GoodsMovementType"
EVERY_CALL = 100  # per cent
POLL_S = 0.2  # how often a read that waits for an event asks again


class ErpControlApi:
    """A test driving ERP 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.noted_prices = None  # the condition records held before automatic changes

    # -- starting it ------------------------------------------------------------

    def start(self, hub_address=None, alone=True):
        """Starts the scenario's simulator with ERP 1 alone (unless not `alone`) and, given
        `hub_address`, set to push price changes there, signed with WEBHOOK_SECRET.
        """
        self.set_up(hub_address, alone)
        return self.simulator.start()

    def set_up(self, hub_address=None, alone=True):
        """Names ERP 1 alone (unless not `alone`) in the simulator's settings and, given
        `hub_address`, the hub's address it pushes price changes to and WEBHOOK_SECRET it
        signs them with; starts nothing.
        """
        if alone:
            self.simulator.name_in_settings(SYSTEMS_SETTING, SYSTEM)
        if hub_address is not None:
            self.simulator.name_in_settings(WEBHOOK_SETTING, hub_address)
            self.simulator.name_in_settings(WEBHOOK_SECRET_SETTING, WEBHOOK_SECRET)

    @staticmethod
    def hub_address_refusal_problems(said, address):
        """What is missing from a refusal to start over the hub's address `address`, given
        what the simulator printed (`said`): it names the setting and says the address is
        not one it can use, never shows the address (it may hold a secret) or the webhook
        secret, and shows no traceback. An empty list when nothing is missing.
        """
        problems = []
        lowered = " ".join(said.lower().split())
        if WEBHOOK_SETTING not in said:
            problems.append("it does not name the setting %s" % WEBHOOK_SETTING)
        if "address" not in lowered:
            problems.append("it does not say the setting is not a usable address")
        if address in said or urlsplit(address).netloc in said:
            problems.append("it shows the address")
        if WEBHOOK_SECRET in said:
            problems.append("it shows the webhook secret")
        if "traceback" in lowered:
            problems.append("it shows a traceback")
        return problems

    # -- calls ------------------------------------------------------------------

    def _send(self, method, path, body=None):
        """Sends one request; returns the JSON answer (None when it has none), or fails the step."""
        http = self.simulator.http()
        if method == "GET":
            response = http.get(path)
        else:
            response = http.fetch(path, method=method, data=body if body is not None else {})
        if not 200 <= response.status < 300:
            raise AssertionError(
                "the control API refused %s %s: %d %s" % (method, path, response.status, response.text()[:400])
            )
        return response.json() if response.text() else None

    def state(self):
        """ERP 1's whole state, as the API gives it."""
        return self._send("GET", SYSTEM_PATH)

    def prices(self):
        """The prices ERP 1 holds, in the kit's form."""
        return self.state()["serves"][PRICES]

    def held(self, kind):
        """The entries of `kind` ERP 1 holds (`sales-orders`, ...), in the kit's form."""
        return self.state()["serves"][kind]

    def sent(self, kind):
        """The entries of `kind` ERP 1 was sent (`sales-order-items`, ...), in the kit's form."""
        return self.state()["received"][kind]

    def sales_orders_for(self, reference):
        """The numbers of the sales orders ERP 1 holds ordered under `reference`, in order."""
        return sorted(str(one.get(SALES_ORDER)) for one in self.held(SALES_ORDERS) if one.get(ORDERED_AS) == reference)

    def order_lines(self, number):
        """The (quantity as a Decimal, unit, product) of each item ERP 1 was sent for sales order `number`."""
        return [(Decimal(str(one.get(ORDERED_QUANTITY))), one.get(ORDERED_UNIT), one.get(MATERIAL))
                for one in self.sent(SALES_ORDER_ITEMS) if str(one.get(SALES_ORDER)) == number]  # fmt: skip

    def material_documents_for(self, reference):
        """The material documents ERP 1 holds posted with the reference document `reference`, as it holds them."""
        return [one for one in self.held(MATERIAL_DOCUMENTS) if one.get(REFERENCE_DOCUMENT) == reference]

    def movement_lines(self, number):
        """(quantity as a Decimal, unit, product, plant, storage location, movement type) of each item ERP 1 was
        sent for material document `number`."""
        return [(Decimal(str(one.get(MOVED_QUANTITY))), one.get(MOVED_UNIT), one.get(MATERIAL), one.get(PLANT),
                 one.get(STORAGE_LOCATION), one.get(MOVEMENT_TYPE))
                for one in self.sent(MATERIAL_DOCUMENT_ITEMS) if str(one.get(MATERIAL_DOCUMENT)) == number]  # fmt: skip

    @staticmethod
    def is_goods_issue(document):
        """Whether a material document ERP 1 holds is a goods issue."""
        return document.get(GOODS_MOVEMENT_CODE) == GOODS_ISSUE

    def product_named(self, name):
        """The product number of the product described as `name` ("Espresso machine")."""
        for product in self.state()["serves"][PRODUCTS]:
            if product.get(DESCRIPTION) == name:
                return product[PRODUCT]
        raise AssertionError("ERP 1 holds no product described as %r" % name)

    def price_record_of(self, product, amount):
        """The condition record of `product`'s price of `amount` ("349.00")."""
        for price in self.prices():
            if price.get(MATERIAL) == product and Decimal(str(price.get(AMOUNT))) == Decimal(amount):
                return price[RECORD]
        raise AssertionError("ERP 1 holds no price of %s for %s" % (amount, product))

    def add_product(self, number, name):
        """Adds the product `number` ("FG#100") described as `name`, with the starting set's other fields."""
        self._send("POST", ENTRIES_PATH % PRODUCTS, {PRODUCT: number, DESCRIPTION: name, **NEW_PRODUCT})

    def delete_every_product(self):
        """Deletes every product ERP 1 holds (their prices stay)."""
        for product in self.state()["serves"][PRODUCTS]:
            self.delete_product(product[PRODUCT])

    def change_price(self, record, amount):
        """Changes the price `record` to `amount` ("359.00")."""
        self._send("PUT", PRICE_PATH % quote(record, safe=""), {AMOUNT: amount})

    def rename_product(self, product, name):
        """Gives the product `product` the description `name`."""
        self._send("PUT", ENTRY_PATH % (PRODUCTS, quote(product, safe="")), {DESCRIPTION: name})

    def delete_product(self, product):
        """Deletes the product `product`."""
        self._send("DELETE", ENTRY_PATH % (PRODUCTS, quote(product, safe="")))

    def delete_price(self, record):
        """Deletes the price `record`."""
        self._send("DELETE", ENTRY_PATH % (PRICES, quote(record, safe="")))

    def add_price(self, record, price):
        """Adds the price `record` with the fields of `price` (a dict of ERP 1's field names)."""
        self._send("POST", SYSTEM_PATH + "/entries/%s" % PRICES, {RECORD: record, **price})

    @staticmethod
    def customer_price(product, sales_area, amount, customer, start):
        """The fields of `product`'s PPR0 price for `customer` in `sales_area`, in rupees, from `start` with no end."""
        organisation, channel = sales_area.split("/")
        return {MATERIAL: product, SALES_ORG: organisation, CHANNEL: channel, CUSTOMER: customer,
                CONDITION_TYPE: "PPR0", AMOUNT: amount, CURRENCY: "INR", VALID_FROM: start.isoformat(),
                VALID_TO: "9999-12-31"}  # fmt: skip

    def price_record_in(self, product, sales_area, amount):
        """The condition record of `product`'s price of `amount` in `sales_area` ("1000/10")."""
        organisation, channel = sales_area.split("/")
        for price in self.prices():
            if (price.get(MATERIAL), price.get(SALES_ORG), price.get(CHANNEL)) == (product, organisation, channel) and (
                Decimal(str(price.get(AMOUNT))) == Decimal(amount)
            ):
                return price[RECORD]
        raise AssertionError("ERP 1 holds no price of %s for %s in %s: %r" % (amount, product, sales_area, self.prices()))

    def price_record_from(self, product, start):
        """The condition record of `product`'s price valid from the day `start` (a date)."""
        for price in self.prices():
            if price.get(MATERIAL) == product and str(price.get(VALID_FROM))[:10] == start.isoformat():
                return price[RECORD]
        raise AssertionError("ERP 1 holds no price for %s from %s: %r" % (product, start, self.prices()))

    @staticmethod
    def push_key(product, sales_area, condition_type, start):
        """The key a push names a price by: "FG-1001|1000|10|PPR0|2026-01-01"."""
        organisation, channel = sales_area.split("/")
        return KEY_SEPARATOR.join((product, organisation, channel, condition_type, start.isoformat()))

    def key_of_price(self, record):
        """The key a push names the price `record` by."""
        for price in self.prices():
            if price.get(RECORD) == record:
                parts = (price.get(MATERIAL), price.get(SALES_ORG), price.get(CHANNEL), price.get(CONDITION_TYPE),
                         str(price.get(VALID_FROM))[:10])  # fmt: skip
                return KEY_SEPARATOR.join(str(part) for part in parts)
        raise AssertionError("ERP 1 holds no price %s" % record)

    def record_of_push_key(self, key):
        """The condition record of the price a push's key names, or None when ERP 1 holds none."""
        for price in self.prices():
            parts = (price.get(MATERIAL), price.get(SALES_ORG), price.get(CHANNEL), price.get(CONDITION_TYPE),
                     str(price.get(VALID_FROM))[:10])  # fmt: skip
            if KEY_SEPARATOR.join(str(part) for part in parts) == key:
                return price[RECORD]
        return None

    def switch_on(self, scenario_words):
        """Switches on, for every call, ERP 1's own failure scenario the spec's words name."""
        if scenario_words not in SCENARIOS:
            raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
        self._send("PUT", SCENARIO_PATH % SCENARIOS[scenario_words], {"on": True, "share": EVERY_CALL})

    def make_rounds_adding(self, rounds, adds):
        """Notes the prices held, then makes `rounds` rounds of automatic changes now,
        each adding `adds` entries of each kind and changing or deleting none.
        """
        self.noted_prices = {price[RECORD] for price in self.prices()}
        self._send("PUT", MODE_PATH, {"mode": "manual", "adds": adds, "changes": 0, "deletes": 0})
        self._send("POST", ROUNDS_PATH, {"rounds": rounds})

    def make_round(self, adds, changes, deletes):
        """Notes the prices held, then makes one round of automatic changes now, adding
        `adds`, changing `changes` and deleting `deletes` entries of each kind.
        """
        self.noted_prices = {price[RECORD] for price in self.prices()}
        # The no-product scenario relies on a round doing products before prices, and on its mix
        # (add 1, change 1, delete 2) deleting the product just added before prices come.
        self._send("PUT", MODE_PATH, {"mode": "manual", "adds": adds, "changes": changes, "deletes": deletes})
        self._send("POST", ROUNDS_PATH, {"rounds": 1})

    # -- what it shows ------------------------------------------------------------

    def events(self):
        """The events ERP 1 sent, newest first, as the API gives them."""
        return self._send("GET", EVENTS_PATH)["events"]

    def event_within(self, keys, answer, seconds):
        """(the price change event for one of `keys` whose answer holds `answer`, or None;
        every event read last), waiting up to `seconds` for it.
        """
        deadline = time.monotonic() + seconds
        while True:
            events = self.events()
            for event in events:
                if (
                    event.get("event") == PRICE_CHANGED
                    and event.get("key") in keys
                    and answer.lower() in str(event.get("answer", "")).lower()
                ):
                    return event, events
            if time.monotonic() >= deadline:
                return None, events
            time.sleep(POLL_S)  # the push is recorded once the hub's answer is back

    def calls(self):
        """The calls ERP 1 answered, newest first, as the API gives them."""
        return self._send("GET", CALLS_PATH)["calls"]

    def calls_ending(self, erp_path):
        """The GET calls whose path ends with `erp_path` (unescaped), newest first."""
        return [
            call
            for call in self.calls()
            if call.get("method") == "GET" and unquote(str(call.get("path", ""))).endswith(erp_path)
        ]

    def calls_since(self, moment):
        """The calls ERP 1 answered at or after `moment` (an aware datetime), newest first."""
        return [call for call in self.calls() if datetime.fromisoformat(str(call.get("at"))) >= moment]

    @staticmethod
    def is_sign_in(call):
        """Whether the call was a sign-in at ERP 1's token address."""
        return unquote(str(call.get("path", ""))).rstrip("/").endswith(TOKEN_PATH_END)

    @staticmethod
    def is_read_of(call, erp_paths):
        """Whether the call was a GET through the read iFlow of one of `erp_paths` (an entity set, or one of its entries)."""
        path = unquote(str(call.get("path", ""))).split("?", 1)[0]
        _, through_read, erp_path = path.partition(READ_IFLOW_PATH)
        return call.get("method") == "GET" and bool(through_read) and any(
            erp_path == one or erp_path.startswith(one + "(") for one in erp_paths)

    @staticmethod
    def through_write(call):
        """Whether the call went through the write iFlow."""
        return WRITE_IFLOW_PATH in unquote(str(call.get("path", "")))

    @staticmethod
    def _write_path(call):
        """The ERP path a call through the write iFlow named, without its query ("" for any other call)."""
        path = unquote(str(call.get("path", ""))).split("?", 1)[0]
        _, through_write, erp_path = path.partition(WRITE_IFLOW_PATH)
        return erp_path if through_write else ""

    def is_post_to(self, call, erp_path):
        """Whether the call was a POST through the write iFlow to the entity set `erp_path`."""
        return call.get("method") == "POST" and self._write_path(call) == erp_path

    def is_token_fetch_on(self, call, erp_path):
        """Whether the call was a GET through the write iFlow of the entity set `erp_path`: a security token's fetch."""
        return call.get("method") == "GET" and self._write_path(call) == erp_path

    @staticmethod
    def source_of(call):
        """The source a call named in its X-Fcon-Source header, as the call log keeps it."""
        headers = call.get("headers") or {}
        for name, value in headers.items():
            if name.lower() == SOURCE_HEADER.lower():
                return value
        return None
