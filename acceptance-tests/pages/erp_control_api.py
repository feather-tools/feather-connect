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
"""

import time
from decimal import Decimal
from urllib.parse import quote, unquote, urlsplit

SYSTEM = "erp-1"
TITLE = "ERP 1"
SYSTEMS_SETTING = "FCON_SIMULATOR_SYSTEMS"
WEBHOOK_SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_URL"

SYSTEM_PATH = "/api/systems/%s" % SYSTEM
MODE_PATH = SYSTEM_PATH + "/mode"
ROUNDS_PATH = SYSTEM_PATH + "/automatic/rounds"
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
PRICE_PATH = SYSTEM_PATH + "/entries/prices/%s"
ENTRIES_PATH = SYSTEM_PATH + "/entries/%s"
EVENTS_PATH = SYSTEM_PATH + "/events"
CALLS_PATH = SYSTEM_PATH + "/calls"

PRODUCTS, PRICES = "products", "prices"
SALES_ORDERS, SALES_ORDER_ITEMS = "sales-orders", "sales-order-items"
MATERIAL_DOCUMENTS, MATERIAL_DOCUMENT_ITEMS = "material-documents", "material-document-items"
PRODUCT, DESCRIPTION = "Product", "ProductDescription"
RECORD, MATERIAL, AMOUNT = "ConditionRecord", "Material", "ConditionRateValue"
# The fields of a product a test adds beside its number and description: those of the starting set's.
NEW_PRODUCT = {"ProductType": "FERT", "BaseUnit": "PC", "ProductGroup": "COFFEE"}
PRICE_CHANGED = "price.changed"
SOURCE_HEADER = "X-Fcon-Source"

# The system's own failure scenarios by the spec's words, and their names in the API.
SCENARIOS = {
    "failed calls": "failed-call",  # one every simulated system has
    "the security token expiring": "csrf-token-expired",
    "the security token fetch failing": "csrf-fetch-failed",
    "the allow-list refusing every call": "allow-list-refused",
}
EVERY_CALL = 100  # per cent
POLL_S = 0.2  # how often a read that waits for an event asks again


class ErpControlApi:
    """A test driving ERP 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.noted_prices = None  # the condition records held before automatic changes

    # -- starting it ------------------------------------------------------------

    def start(self, hub_address=None):
        """Starts the scenario's simulator with ERP 1 alone and, given
        `hub_address`, set to push price changes there.
        """
        self.set_up(hub_address)
        return self.simulator.start()

    def set_up(self, hub_address=None):
        """Names ERP 1 alone in the simulator's settings and, given `hub_address`,
        the hub's address it pushes price changes to; starts nothing.
        """
        self.simulator.name_in_settings(SYSTEMS_SETTING, SYSTEM)
        if hub_address is not None:
            self.simulator.name_in_settings(WEBHOOK_SETTING, hub_address)

    @staticmethod
    def hub_address_refusal_problems(said, address):
        """What is missing from a refusal to start over the hub's address `address`, given
        what the simulator printed (`said`): it names the setting and says the address is
        not one it can use, never shows the address (it may hold a secret) and shows no
        traceback. An empty list when nothing is missing.
        """
        problems = []
        lowered = " ".join(said.lower().split())
        if WEBHOOK_SETTING not in said:
            problems.append("it does not name the setting %s" % WEBHOOK_SETTING)
        if "address" not in lowered:
            problems.append("it does not say the setting is not a usable address")
        if address in said or urlsplit(address).netloc in said:
            problems.append("it shows the address")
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
            self._send("DELETE", ENTRIES_PATH % PRODUCTS + "/" + quote(product[PRODUCT], safe=""))

    def change_price(self, record, amount):
        """Changes the price `record` to `amount` ("359.00")."""
        self._send("PUT", PRICE_PATH % quote(record, safe=""), {AMOUNT: amount})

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

    def event_within(self, record, answer, seconds):
        """(the price change event for `record` whose answer holds `answer`, or None;
        every event read last), waiting up to `seconds` for it.
        """
        deadline = time.monotonic() + seconds
        while True:
            events = self.events()
            for event in events:
                if (
                    event.get("event") == PRICE_CHANGED
                    and event.get("key") == record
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

    @staticmethod
    def source_of(call):
        """The source a call named in its X-Fcon-Source header, as the call log keeps it."""
        headers = call.get("headers") or {}
        for name, value in headers.items():
            if name.lower() == SOURCE_HEADER.lower():
                return value
        return None
