"""The simulator's control API, as a test drives the light ERP 1 through it (the kit's control
API, simulator/README.md): the simulator started with ERP 1, what ERP 1 holds and was sent, and
its own failure scenario. Every route, setting and name lives here; the steps only say what a
test does.

Routes, under /api/systems/erp-1: `GET` (its whole state: the materials and prices it serves
under `serves`), `GET received/sales` (the sales programs posted: `{"sales": [{"bill",
"sold_at", "currency", "total", "lines"}]}`, `lines` the count of a sale's lines) and
`PUT scenarios/<scenario>` (`{"on", "share"}`).
"""

from pages.erp_program import AMOUNT, BILL, MATERIAL, NAME, SALES, TOTAL, amount_of

SYSTEM = "erp-1"
TITLE = "ERP 1"
SYSTEMS_SETTING = "FCON_SIMULATOR_SYSTEMS"

SYSTEM_PATH = "/api/systems/%s" % SYSTEM
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
RECEIVED_PATH = SYSTEM_PATH + "/received/%s"

# The material each name stands for, in the words of the specs (ERP 1's starting set).
MATERIAL_NAMES = {
    "Espresso machine": "FG-1001",
    "Coffee grinder": "FG-1002",
    "Milk frother": "FG-1003",
    "Masala tea": "TEA-001",
    "Ginger tea": "TEA-002",
}

# ERP 1's own failure scenario by the spec's words, and its name in the API.
SCENARIOS = {"access tokens expired": "access-tokens-expired"}


class ErpControlApi:
    """A test driving ERP 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator

    def start(self, alone=True):
        """Starts the scenario's simulator with ERP 1 alone (unless not `alone`); returns its base address."""
        if alone:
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

    @staticmethod
    def material_named(name):
        """The material number of the material the words name ("Coffee grinder": "FG-1002")."""
        if name not in MATERIAL_NAMES:
            raise ValueError("ERP 1 holds no material named %r: one of %s" % (name, ", ".join(MATERIAL_NAMES)))
        return MATERIAL_NAMES[name]

    def name_of(self, material):
        """The name ERP 1 holds for `material`."""
        names = [one.get(NAME) for one in self._send("GET", SYSTEM_PATH)["serves"]["materials"]
                 if one.get(MATERIAL) == material]  # fmt: skip
        if len(names) != 1:
            raise AssertionError("ERP 1 holds no one material %s: %r" % (material, names))
        return names[0]

    def price_of(self, material):
        """The amount of `material`'s price ERP 1 holds, as a Decimal; None when it holds none."""
        prices = [amount_of(one.get(AMOUNT)) for one in self._send("GET", SYSTEM_PATH)["serves"]["prices"]
                  if one.get(MATERIAL) == material]  # fmt: skip
        return prices[0] if prices else None

    def sales_sent(self, bill):
        """The sales ERP 1 was sent of `bill`, each its total as a Decimal."""
        sales = self._send("GET", RECEIVED_PATH % SALES)[SALES]
        return [amount_of(sale.get(TOTAL)) for sale in sales if sale.get(BILL) == bill]

    def switch_on(self, scenario_words, share=100):
        """Switches on ERP 1's failure scenario the spec's words name, for the share of calls (in per cent)."""
        if scenario_words not in SCENARIOS:
            raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
        self._send("PUT", SCENARIO_PATH % SCENARIOS[scenario_words], {"on": True, "share": share})
