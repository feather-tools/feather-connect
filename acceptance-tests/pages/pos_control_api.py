"""The simulator's control API as a test drives POS 1: its
failure scenarios, its invoices and what it was sent. Every route, body and
name lives here (the kit's control API of openspec/changes/simulator-app,
design decision 6, and openspec/changes/pos-simulator's design); the steps
only say what a test does, in the spec's words.

Routes, under /api/systems/pos-1: `GET` (its whole state, the invoices under
`serves.invoices`), `PUT scenarios/<scenario>`, `PUT scenarios` (every one at once; with only
`{"share"}`, each keeps being on or off as it was), `PUT entries/invoices/<invoice_id>`,
`GET received/<kind>` for the kinds `items` and `prices`, `PUT mode` and `POST automatic/rounds`
(a round of automatic changes made now).
"""

from pages.pos_program import as_decimal

SYSTEM_PATH = "/api/systems/pos-1"
SCENARIO_PATH = SYSTEM_PATH + "/scenarios/%s"
EVERY_SCENARIO_PATH = SYSTEM_PATH + "/scenarios"
INVOICE_PATH = SYSTEM_PATH + "/entries/invoices/%s"
RECEIVED_PATH = SYSTEM_PATH + "/received/%s"
MODE_PATH = SYSTEM_PATH + "/mode"
ROUNDS_PATH = SYSTEM_PATH + "/automatic/rounds"

INVOICES, ITEMS, PRICES = "invoices", "items", "prices"
INVOICE_ID, INVOICE_NUMBER, TOTAL = "invoice_id", "invoice_number", "total"
NAME, SKU, RATE = "name", "sku", "rate"

# The failure scenarios by the spec's words, and their names in the API: the
# common one (failed calls) and the POS's own (design decisions 2 to 4 and 7).
SCENARIOS = {
    "failed calls": "failed-call",
    "the refresh token being refused": "refresh-refused",
    "items being refused": "record-refused",
    "the daily limit being reached": "day-limit-reached",
    "access tokens expired": "access-tokens-expired",
}
# The share of the calls a scenario applies to, by the spec's words, in per cent.
SHARES = {"every call": 100, "a quarter of the calls": 25}


class PosControlApi:
    """A test driving POS 1 through the control API of the scenario's simulator."""

    def __init__(self, simulator):
        self.simulator = simulator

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
        if scenario_words not in SCENARIOS:
            raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
        if share_words not in SHARES:
            raise ValueError("no share %r: one of %s" % (share_words, ", ".join(SHARES)))
        self._send("PUT", SCENARIO_PATH % SCENARIOS[scenario_words], {"on": True, "share": SHARES[share_words]})

    def switch_off(self, scenario_words):
        """Switches off the failure scenario the spec's words name."""
        if scenario_words not in SCENARIOS:
            raise ValueError("no failure scenario %r: one of %s" % (scenario_words, ", ".join(SCENARIOS)))
        self._send("PUT", SCENARIO_PATH % SCENARIOS[scenario_words], {"on": False, "share": SHARES["every call"]})

    def give_every_scenario_share(self, share_words):
        """Gives every failure scenario of POS 1 the share of calls the words name, in one step,
        each left on or off as it was (as the control page's Save of every scenario does).
        """
        if share_words not in SHARES:
            raise ValueError("no share %r: one of %s" % (share_words, ", ".join(SHARES)))
        self._send("PUT", EVERY_SCENARIO_PATH, {"share": SHARES[share_words]})

    def expire_access_tokens_now(self):
        """Makes every access token given so far expire (the POS's own scenario, switched on)."""
        self.switch_on("access tokens expired")

    def invoice_id_of(self, number):
        """The invoice_id of the invoice numbered `number` ("INV-000001") POS 1 holds."""
        for invoice in self._send("GET", SYSTEM_PATH)["serves"][INVOICES]:
            if invoice.get(INVOICE_NUMBER) == number:
                return invoice[INVOICE_ID]
        raise AssertionError("POS 1 holds no invoice numbered %r" % number)

    def invoice_ids(self):
        """The invoice_id of every invoice POS 1 holds."""
        return {invoice[INVOICE_ID] for invoice in self._send("GET", SYSTEM_PATH)["serves"][INVOICES]}

    def make_round_adding(self, invoices):
        """Makes one round of automatic changes now, adding `invoices` invoices and changing or deleting none."""
        self._send("PUT", MODE_PATH, {"mode": "manual", "adds": invoices, "changes": 0, "deletes": 0})
        self._send("POST", ROUNDS_PATH, {"rounds": 1})

    def change_total(self, number, total):
        """Changes the total of the invoice numbered `number` to `total` ("1500.00")."""
        self._send("PUT", INVOICE_PATH % self.invoice_id_of(number), {TOTAL: total})

    def items_sent(self):
        """The items POS 1 was sent, each as (name, SKU)."""
        return [(item.get(NAME), item.get(SKU)) for item in self._send("GET", RECEIVED_PATH % ITEMS)[ITEMS]]

    def prices_sent_for(self, sku):
        """The prices POS 1 was sent for the item with `sku`, as Decimals."""
        prices = self._send("GET", RECEIVED_PATH % PRICES)[PRICES]
        return [as_decimal(price.get(RATE)) for price in prices if price.get(SKU) == sku]
