"""The simulator's control page, as a person sees it in the browser: a strip
with a chip per simulated system, then a card per system, each a section
labelled by its title, with its address, its mode, whether its calls are
flaky, and tabs for what it holds, what it was sent, the calls it received,
the events it sent, its failure scenarios and its API. Every route, label,
caption and text lives here (the build contract of
openspec/changes/simulator-app, design decisions 4 and 9); the steps only ask
questions.

What the page holds for ERP 1 (its card, `<section>` labelled by its `<h2>` "ERP 1"):

- Its address as a full URL (`http://127.0.0.1:<port>/systems/erp-1/`), a switch named
  "Automatic mode" (checked in automatic mode) and a pill "Flaky: off" or "Flaky: <n> on".
- Tab links, one shown at a time; the one shown is chosen in the address's query, one
  parameter per system (`/?erp-1=prices`): the first tab, its products, needs none.
- On the products tab a table captioned "Products" (columns Product, Description, ...), on the
  prices tab one captioned "Prices" (columns Condition record, Product, Amount, ...), a row per
  entry with a link "Edit" and a button "Delete". "Edit" opens the row in place as a form with a
  field labelled "Amount" and a button "Save"; both answer with the page again, on that tab.
- On the received tab a table captioned "Calls received, newest first" (columns When, Call,
  X-Fcon-Source, Answer, Time), the Call naming the method and the path under its address.
- The tables refresh themselves every 2 seconds (HTMX), without the page being reloaded.
"""

import re

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

SYSTEM_TITLE = "ERP 1"
SYSTEM_ADDRESS = "/systems/erp-1/"
PRODUCTS_TAB = "/"  # the first tab needs no query
PRICES_TAB = "/?erp-1=prices"
RECEIVED_TAB = "/?erp-1=received"
AUTOMATIC_SWITCH = "Automatic mode"
FLAKY_PILL = re.compile(r"Flaky: (off|(\d+) on)")

PRODUCTS_CAPTION = "Products"
PRICES_CAPTION = "Prices"
CALLS_CAPTION = "Calls received, newest first"
PRODUCT, RECORD, AMOUNT = "Product", "Condition record", "Amount"
CALL, ANSWER, TIME = "Call", "Answer", "Time"

EDIT = re.compile(r"^Edit\b")  # "Edit 0000001002": the row's key follows, for a screen reader
DELETE = re.compile(r"^Delete\b")
SAVE = "Save"

READ_OF_THE_PRICES = ("GET", "/http/fcon/read/", "A_SlsPrcgCndnRecdValidity")
REFUSED = "refused"  # the answer's words, in any case: "Refused call"
TIME_TAKEN = re.compile(r"\d+(?:\.\d+)?\s*(?:ms|s)\b")

# A mark the page carries from the moment it is opened: a reload would lose it.
OPENED_MARK = "() => { window.fconOpenedOnce = true; }"
STILL_MARKED = "() => window.fconOpenedOnce === true"

ANSWERED_WITHIN_MS = 10_000  # a form's answer, or a table's row after it


class SimulatorControlPage:
    """The user's browser on the control page of the scenario's simulator, at ERP 1's card."""

    def __init__(self, world, simulator, accessibility):
        self.world = world
        self.simulator = simulator
        self.accessibility = accessibility
        self.page = None

    def open(self, tab=PRODUCTS_TAB):
        """Opens the control page at ERP 1's `tab` in the user's browser and checks it for accessibility."""
        self.page = self.world.signed_out()
        self.page.goto(self.simulator.url(tab))
        expect(self._card()).to_be_visible()
        self.page.evaluate(OPENED_MARK)
        self.accessibility.check("the simulator's control page", self.page)
        return self.page

    def open_at_prices(self):
        """Opens the control page at ERP 1's prices tab."""
        return self.open(PRICES_TAB)

    def _opened(self):
        """The page, opened now unless the user already has it open."""
        if self.page is None:
            self.open()
        return self.page

    def _card(self):
        return self.page.get_by_role("region", name=SYSTEM_TITLE, exact=True)

    def _table(self, caption):
        return self._card().get_by_role("table", name=caption, exact=True)

    def _rows(self, caption):
        """The rows of a table of ERP 1's card, each as {column: text}."""
        table = self._table(caption)
        expect(table).to_be_visible()
        headers = [text.strip() for text in table.get_by_role("columnheader").all_inner_texts()]
        rows = []
        for row in table.get_by_role("row").all():
            cells = row.locator("td, th")
            if row.get_by_role("columnheader").count() == cells.count() or cells.count() == 1:
                continue  # the header row, or "Nothing yet."
            texts = [text.strip() for text in cells.all_inner_texts()]
            rows.append(dict(zip(headers, texts, strict=False)))
        return rows

    def _row_of(self, caption, product):
        return self._table(caption).get_by_role("row").filter(has_text=product)

    def shows_system(self):
        """(yes?, what it shows): ERP 1's card, with its full address."""
        self._opened()
        card = self._card()
        address = self.simulator.url(SYSTEM_ADDRESS)
        text = card.inner_text() if card.count() else "(no card %r)" % SYSTEM_TITLE
        return address in text, text[:600]

    def mode(self):
        """ERP 1's mode as the page shows it: "manual" or "automatic"."""
        self._opened()
        return "automatic" if self._card().get_by_role("switch", name=AUTOMATIC_SWITCH).is_checked() else "manual"

    def failure_scenarios_on(self):
        """How many of ERP 1's failure scenarios its card says are on (0 when it says off)."""
        self._opened()
        text = self._card().inner_text()
        found = FLAKY_PILL.search(text)
        if found is None:
            raise AssertionError("ERP 1's card says nothing of its flaky calls: %r" % text[:400])
        return int(found.group(2) or 0)

    def prices(self):
        """The prices the page shows, as sorted (condition record, product, amount) rows, on the prices tab."""
        self.open(PRICES_TAB)
        return sorted((row.get(RECORD), row.get(PRODUCT), row.get(AMOUNT)) for row in self._rows(PRICES_CAPTION))

    def prices_of(self, product):
        """The amounts of `product`'s prices the open page shows on the prices tab."""
        if self.page is None:
            self.open(PRICES_TAB)
        return [row.get(AMOUNT) for row in self._rows(PRICES_CAPTION) if row.get(PRODUCT) == product]

    def change_price(self, product, amount):
        """Edits `product`'s price in place on the prices tab, gives it `amount` ("135.00") and saves it."""
        self.open(PRICES_TAB)
        self._row_of(PRICES_CAPTION, product).get_by_role("link", name=EDIT).click()
        prices = self._table(PRICES_CAPTION)
        prices.get_by_label(AMOUNT).fill(amount)
        prices.get_by_role("button", name=SAVE).click()
        expect(self._row_of(PRICES_CAPTION, product)).to_contain_text(amount, timeout=ANSWERED_WITHIN_MS)

    def delete_product(self, product):
        """Deletes `product` with its row's button on the products tab."""
        self.open(PRODUCTS_TAB)
        self._row_of(PRODUCTS_CAPTION, product).get_by_role("button", name=DELETE).click()
        expect(self._row_of(PRODUCTS_CAPTION, product)).to_have_count(0, timeout=ANSWERED_WITHIN_MS)

    def shows_price_within(self, product, amount, seconds):
        """(yes?, amounts shown): whether the open page comes to show `product`'s
        price at `amount` within `seconds`, without being reloaded."""
        try:
            expect(self._row_of(PRICES_CAPTION, product)).to_contain_text(amount, timeout=seconds * 1000)
        except AssertionError:
            pass
        shown = self.prices_of(product)
        return shown == [amount], shown

    def was_not_reloaded(self):
        """Whether the page is still the document that was opened, not a reload of it."""
        try:
            return bool(self.page.evaluate(STILL_MARKED))
        except PlaywrightError:
            return False

    def refused_reads_of_the_prices(self):
        """(the calls answered as refused that read the prices, with a time
        taken; every call the page lists), the page opened now on the received tab."""
        self.open(RECEIVED_TAB)
        calls = self._rows(CALLS_CAPTION)
        found = [
            call
            for call in calls
            if all(part in call.get(CALL, "") for part in READ_OF_THE_PRICES)
            and REFUSED in call.get(ANSWER, "").lower()
            and TIME_TAKEN.search(call.get(TIME, ""))
        ]
        return found, calls
