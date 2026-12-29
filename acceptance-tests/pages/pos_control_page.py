"""The simulator's control page, as a person sees the light POS 1 in the browser: its card, with
the bills and bill lines it holds and what it was sent. Every label, caption and column lives here
(the kit's page, simulator/README.md); the steps only ask questions.

What the page holds for POS 1:

- A card, `<section>` labelled by its `<h2>` "POS 1", showing one tab at a time; the one shown
  is chosen in the address's query (`/?pos-1=items`), the first tab, its bills, needing none.
- On its Bills tab a table captioned "Bills", and below it the ordinary add form, a group
  "Add to Bills" with the fields "Bill", "Sold at" and "Currency" and the button "Add"; on its
  Bill lines tab the table "Bill lines" and the group "Add to Bill lines" (fields "Line id",
  "Bill", "Line", "Material", "Name", "Quantity", "Price"). A line's id is its bill and its
  number, "B-0006-1".
- On its Items tab a table captioned "Sent to it: Items" (columns Material, Name, Unit), on its
  Prices tab one captioned "Sent to it: Prices" (columns Material, Amount, Currency).
"""

from playwright.sync_api import expect

from pages.pos_program import as_decimal

BILLS_TAB = "/"
BILL_LINES_TAB = "/?pos-1=bill-lines"
ITEMS_TAB = "/?pos-1=items"
PRICES_TAB = "/?pos-1=prices"
SYSTEM_TITLE = "POS 1"
BILLS_CAPTION, BILL_LINES_CAPTION = "Bills", "Bill lines"
ITEMS_SENT_CAPTION = "Sent to it: Items"
PRICES_SENT_CAPTION = "Sent to it: Prices"
ADD_TO = "Add to %s"
ADD = "Add"
MATERIAL, NAME, AMOUNT = "Material", "Name", "Amount"
BILL_FIELDS = ("Bill", "Sold at", "Currency")
LINE_FIELDS = ("Line id", "Bill", "Line", "Material", "Name", "Quantity", "Price")
RUPEES = "INR"
SOLD_AT = "2027-01-07T10:00:00Z"  # when a bill rung up by hand was sold, as the words give no time
# The names of the materials a line may sell, as the ERP names them (its starting set).
MATERIAL_NAMES = {
    "FG-1001": "Espresso machine",
    "FG-1002": "Coffee grinder",
    "FG-1003": "Milk frother",
    "TEA-001": "Masala tea",
    "TEA-002": "Ginger tea",
}
ANSWERED_WITHIN_MS = 10_000  # a form's answer, with the new row in its table


class PosControlPage:
    """The user's browser on the control page of the scenario's simulator, at POS 1's card."""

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
        table = self._section().get_by_role("table", name=caption, exact=True)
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

    def _add(self, tab, caption, values):
        """Adds an entry with the add form of the table `caption` on `tab`, filling each field of `values`
        ({label: text}), and waits for its row, the first value its key."""
        self.open(tab)
        form = self._section().get_by_role("group", name=ADD_TO % caption, exact=True)
        for label, value in values.items():
            form.get_by_label(label, exact=True).fill(value)
        form.get_by_role("button", name=ADD, exact=True).click()
        key = next(iter(values.values()))
        table = self._section().get_by_role("table", name=caption, exact=True)
        expect(table.get_by_role("row").filter(has_text=key)).not_to_have_count(0, timeout=ANSWERED_WITHIN_MS)

    def add_bill(self, bill, lines):
        """Rings up `bill` on the page: the bill added, then each of `lines` ((quantity, material, price "135.00"))
        added as a line of it, numbered from 1."""
        self._add(BILLS_TAB, BILLS_CAPTION, dict(zip(BILL_FIELDS, (bill, SOLD_AT, RUPEES), strict=True)))
        for number, (quantity, material, price) in enumerate(lines, start=1):
            values = ("%s-%d" % (bill, number), bill, str(number), material, MATERIAL_NAMES.get(material, material),
                      str(quantity), price)  # fmt: skip
            self._add(BILL_LINES_TAB, BILL_LINES_CAPTION, dict(zip(LINE_FIELDS, values, strict=True)))

    def items_sent(self):
        """The items the page shows among what POS 1 was sent, each as (material, name), the page opened now."""
        self.open(ITEMS_TAB)
        return [(row.get(MATERIAL), row.get(NAME)) for row in self._rows(ITEMS_SENT_CAPTION)]

    def prices_sent_for(self, material):
        """The prices the page shows among what POS 1 was sent for `material`, as Decimals, the page opened now."""
        self.open(PRICES_TAB)
        return [as_decimal(row.get(AMOUNT)) for row in self._rows(PRICES_SENT_CAPTION) if row.get(MATERIAL) == material]
