"""The simulator's control API as a test drives the light POS 1 (the kit's control API,
simulator/README.md): the simulator started with POS 1, its failure scenarios, and what it was
sent. Every route, body and name lives here; the steps only say what a test does, in the spec's
words.

Routes, under /api/systems/pos-1: `PUT scenarios/<scenario>` (`{"on", "share"}`) and
`GET received/<kind>` for the kinds `items` (`{"material", "name", "unit"}`) and `prices`
(`{"material", "amount", "currency"}`), each kept by material number.
"""

from pages.pos_program import AMOUNT, MATERIAL, NAME, as_decimal

SYSTEM = "pos-1"
SYSTEMS_SETTING = "FCON_SIMULATOR_SYSTEMS"
SYSTEM_PATH = "/api/systems/%s" % SYSTEM
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
RECEIVED_PATH = SYSTEM_PATH + "/received/%s"
ITEMS, PRICES = "items", "prices"

# The failure scenarios by the spec's words, and their names in the API: a common one and POS 1's own.
SCENARIOS = {
    "failed calls": "failed-call",
    "the refresh token being refused": "refresh-refused",
    "access tokens expired": "access-tokens-expired",
}
# The share of the calls a scenario applies to, by the spec's words, in per cent.
SHARES = {"every call": 100, "a quarter of the calls": 25}


def _scenario(scenario_words):
    """The failure scenario's name in the API, for the spec's words."""
    if scenario_words not in SCENARIOS:
        raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
    return SCENARIOS[scenario_words]


class PosControlApi:
    """A test driving POS 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator

    def start(self, alone=True):
        """Starts the scenario's simulator with POS 1 alone (unless not `alone`), unless it already runs."""
        if alone and self.simulator.base_url is None:
            self.simulator.name_in_settings(SYSTEMS_SETTING, SYSTEM)
        return self.simulator.start()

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

    def switch_on(self, scenario_words, share_words="every call"):
        """Switches on the failure scenario the spec's words name, for the share of calls they name."""
        if share_words not in SHARES:
            raise ValueError("no share %r: one of %s" % (share_words, ", ".join(SHARES)))
        self._send("PUT", SCENARIO_PATH % _scenario(scenario_words), {"on": True, "share": SHARES[share_words]})

    def switch_off(self, scenario_words):
        """Switches off the failure scenario the spec's words name."""
        self._send("PUT", SCENARIO_PATH % _scenario(scenario_words), {"on": False, "share": SHARES["every call"]})

    def expire_access_tokens_now(self):
        """Makes every access token given so far expire (POS 1's own scenario, switched on)."""
        self.switch_on("access tokens expired")

    def items_sent(self):
        """The items POS 1 was sent, each as (material, name)."""
        return [(item.get(MATERIAL), item.get(NAME)) for item in self._send("GET", RECEIVED_PATH % ITEMS)[ITEMS]]

    def prices_sent_for(self, material):
        """The prices POS 1 holds as sent for `material`, as Decimals (one, as a repeat replaces it)."""
        prices = self._send("GET", RECEIVED_PATH % PRICES)[PRICES]
        return [as_decimal(price.get(AMOUNT)) for price in prices if price.get(MATERIAL) == material]
