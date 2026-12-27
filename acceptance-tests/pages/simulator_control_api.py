"""The simulator's control API, as an acceptance or contract test drives it:
ERP 1's mode, its failure scenarios one by one or all at once, its flaky calls,
its entries, rounds of automatic changes, reset, and its description of its
calls. Every route, body and name lives here (the build contract of
openspec/changes/simulator-app, design decisions 5, 6 and 10); the steps only say
what a test does, in the spec's words.

Routes, under /api/systems/erp-1: `GET` (its whole state: `flaky`, `scenarios` as
`[{"name", "on", "share"}]`, `serves.products`, `serves.prices`), `PUT mode`,
`POST automatic/rounds`, `PUT scenarios/<scenario>` (`{"on", "share"}`), `PUT scenarios`
(every one at once: `{"on"}`, `{"share"}` or both), `PUT flaky` (`{"on"}`), `PUT` and `DELETE
entries/<kind>/<key>`, `POST reset` and `GET openapi.json` (its OpenAPI 3.1 description). Every
change answers 2xx; anything else fails the step with what the simulator said.
"""

from decimal import Decimal
from urllib.parse import quote

SYSTEM = "erp-1"
SYSTEM_PATH = "/api/systems/%s" % SYSTEM
MODE_PATH = SYSTEM_PATH + "/mode"
ROUNDS_PATH = SYSTEM_PATH + "/automatic/rounds"
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
EVERY_SCENARIO_PATH = SYSTEM_PATH + "/scenarios"
FLAKY_PATH = SYSTEM_PATH + "/flaky"
ENTRY_PATH = SYSTEM_PATH + "/entries/%s/%s"
RESET_PATH = SYSTEM_PATH + "/reset"
DESCRIPTION_PATH = SYSTEM_PATH + "/openapi.json"

PRODUCTS, PRICES = "products", "prices"
PRODUCT, RECORD, MATERIAL, AMOUNT = "Product", "ConditionRecord", "Material", "ConditionRateValue"
MANUAL, AUTOMATIC = "manual", "automatic"

# The failure scenarios by the spec's words, and their names in the API.
SCENARIOS = {
    "the call limit being reached": "call-limit-reached",
    "failed calls": "failed-call",
    "duplicated entries": "duplicates",
    "refused calls": "refused-call",
    "late rows (an entry changed in the last 30 seconds is held back from reads)": "late-rows",
}
# The share of the calls a scenario applies to, by the spec's words, in per cent.
SHARES = {"every call": 100, "half of the calls": 50, "a quarter of the calls": 25}


def share_of(share_words):
    """The share of calls the spec's words name, in per cent."""
    if share_words not in SHARES:
        raise ValueError("no share %r: one of %s" % (share_words, ", ".join(SHARES)))
    return SHARES[share_words]


def scenario_named(scenario_words):
    """The failure scenario's name in the API, for the spec's words."""
    if scenario_words not in SCENARIOS:
        raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
    return SCENARIOS[scenario_words]


class SimulatorControlApi:
    """A test driving ERP 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator
        self.switched_on = None  # the scenario a test switched on last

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

    def price_record_of(self, product):
        """The condition record of `product`'s one price ERP 1 holds."""
        records = [price[RECORD] for price in self.state()["serves"][PRICES] if price.get(MATERIAL) == product]
        if len(records) != 1:
            raise AssertionError("expected one price of %s, ERP 1 holds %r" % (product, records))
        return records[0]

    def put_in_automatic_mode(self, adds, interval_s):
        """Automatic mode: `adds` entries of each kind added every `interval_s` seconds, none changed or deleted."""
        self._send("PUT", MODE_PATH, {"mode": AUTOMATIC, "interval_seconds": interval_s, "adds": adds,
                                      "changes": 0, "deletes": 0})  # fmt: skip

    def put_in_manual_mode(self):
        """Manual mode: the entries change only when someone changes them."""
        self._send("PUT", MODE_PATH, {"mode": MANUAL})

    def make_rounds(self, rounds):
        """Makes `rounds` rounds of automatic changes now, with the mix set."""
        self._send("POST", ROUNDS_PATH, {"rounds": rounds})

    def switch_on(self, scenario_words, share_words):
        """Switches on the failure scenario the spec's words name, for the share of calls they name."""
        scenario = scenario_named(scenario_words)
        self._send("PUT", SCENARIO_PATH % scenario, {"on": True, "share": share_of(share_words)})
        self.switched_on = scenario

    def switch_off_the_last(self):
        """Switches off the failure scenario a test switched on last."""
        if self.switched_on is None:
            raise RuntimeError("no failure scenario was switched on in this scenario")
        self._send("PUT", SCENARIO_PATH % self.switched_on, {"on": False, "share": 100})

    def switch_on_every_scenario(self, share_words):
        """Switches on every failure scenario of ERP 1 at once, each for the share of calls the words name."""
        self._send("PUT", EVERY_SCENARIO_PATH, {"on": True, "share": share_of(share_words)})

    def scenarios(self):
        """ERP 1's failure scenarios as set, each as {name: (on, share)}."""
        return {scenario["name"]: (scenario["on"], scenario["share"]) for scenario in self.state()["scenarios"]}

    def setting_of(self, scenario_words):
        """(on, share) of the failure scenario the spec's words name, as set."""
        return self.scenarios()[scenario_named(scenario_words)]

    def switch_flaky_calls(self, on):
        """Switches ERP 1's flaky calls off (no failure scenario applies, each kept as set) or back on."""
        self._send("PUT", FLAKY_PATH, {"on": on})

    def change_price(self, product, amount):
        """Changes `product`'s one price to `amount` ("135.00")."""
        record = self.price_record_of(product)
        self._send("PUT", ENTRY_PATH % (PRICES, quote(record, safe="")), {AMOUNT: str(Decimal(amount))})

    def delete_product(self, product):
        """Deletes `product`."""
        self._send("DELETE", ENTRY_PATH % (PRODUCTS, quote(product, safe="")))

    def reset(self):
        """Resets ERP 1 to its starting set, with the default seed."""
        self._send("POST", RESET_PATH, {})

    def description(self):
        """ERP 1's description of its calls, as a developer downloads it: the OpenAPI document."""
        return self._send("GET", DESCRIPTION_PATH)
