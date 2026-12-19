"""The simulator's control page, as a person sees POS 1 in
the browser: its section, labelled by its title, with what it was sent. Every
label, caption and column lives here (the kit's page of
openspec/changes/simulator-app, design decision 4, with the POS's kinds of
openspec/changes/pos-simulator, design decision 5); the steps only ask
questions.

What the page holds for POS 1:

- A card, `<section>` labelled by its `<h2>` "POS 1", showing one tab at a time; the one shown
  is chosen in the address's query (`/?pos-1=items`).
- On its Items tab a table captioned "Sent to it: Items" (among its columns Name, SKU and Rate),
  a row per item as it was sent; on its Prices tab one captioned "Sent to it: Prices" (among its
  columns SKU and Rate), a row per price change.
"""

from playwright.sync_api import expect

from pages.pos_program import as_decimal

ITEMS_TAB = "/?pos-1=items"
PRICES_TAB = "/?pos-1=prices"
SYSTEM_TITLE = "POS 1"
ITEMS_SENT_CAPTION = "Sent to it: Items"
PRICES_SENT_CAPTION = "Sent to it: Prices"
NAME, SKU, RATE = "Name", "SKU", "Rate"


class PosControlPage:
    """The user's browser on the control page of the scenario's simulator, at POS 1's section."""

    def __init__(self, world, simulator, accessibility):
        self.world = world
        self.simulator = simulator
        self.accessibility = accessibility
        self.page = None

    def open(self, tab=ITEMS_TAB):
        """Opens the control page at POS 1's `tab` in the user's browser and checks it for accessibility."""
        self.page = self.world.signed_out()
        self.page.goto(self.simulator.url(tab))
        expect(self._section()).to_be_visible()
        self.accessibility.check("the simulator's control page, with POS 1", self.page)
        return self.page

    def _section(self):
        return self.page.get_by_role("region", name=SYSTEM_TITLE, exact=True)

    def _rows(self, caption):
        """The rows of a table of POS 1's section, each as {column: text}."""
        table = self._section().get_by_role("table", name=caption)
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

    def items_sent(self):
        """The items the page shows among what POS 1 was sent, each as (name, SKU), the page opened now."""
        self.open(ITEMS_TAB)
        return [(row.get(NAME), row.get(SKU)) for row in self._rows(ITEMS_SENT_CAPTION)]

    def prices_sent_for(self, sku):
        """The prices the page shows among what POS 1 was sent for the item with `sku`, as Decimals,
        the page opened now on its Prices tab."""
        self.open(PRICES_TAB)
        return [as_decimal(row.get(RATE)) for row in self._rows(PRICES_SENT_CAPTION) if row.get(SKU) == sku]
