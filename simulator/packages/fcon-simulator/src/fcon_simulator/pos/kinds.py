"""POS 1's kinds of entry: the bills and bill lines it serves, the items and prices it is sent (task 3.3).

A bill and a bill line are each added with the control page's ordinary form (design decision 4);
a line names its bill, and a bill is served with its lines (bills.py). Items and prices are kept by
material number, the ERP's number for the item. Automatic mode's makers number a new bill after the
B- bills held and those lines name, sold today, and add a line, of one of CATALOGUE's materials, to
the newest bill without lines (a bill made in the same round), else to a bill held drawn at random:
ERP 1 refuses a sale without lines.
"""

import random
import re

from fcon_simulator.kit import Entry, EntryKind, Field, Making, Refusal

CURRENCY = "INR"  # every amount is in rupees
BILL_NUMBER = re.compile(r"B-([0-9]{1,9})")  # B-0001 and on: the numbers made bills take
MOST_QUANTITY = 5  # a made line sells from 1 to this many
OPENING_HOUR, CLOSING_HOUR = 9, 20  # a made bill is sold between these hours, UTC
# The materials a made line sells: material number, name, price in rupees (the ERP's starting set).
CATALOGUE = (
    ("FG-1001", "Espresso machine", "349.00"),
    ("FG-1002", "Coffee grinder", "129.00"),
    ("FG-1003", "Milk frother", "59.00"),
    ("TEA-001", "Masala tea", "120.00"),
    ("TEA-002", "Ginger tea", "110.00"),
)


def make_bill(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new bill, numbered after the B- bills held and those lines name, sold today on the system's clock.

    A line can outlive its bill (deleted on the control page); a new bill under that number would
    take its lines, so the number goes past it too.
    """
    named = [*making.held["bills"], *(str(line["bill"]) for line in making.entries.get("bill-lines", ()))]
    numbers = [int(found.group(1)) for key in named if (found := BILL_NUMBER.fullmatch(key))]
    hour, minute = rng.randint(OPENING_HOUR, CLOSING_HOUR - 1), rng.randint(0, 59)
    sold_at = f"{making.today.isoformat()}T{hour:02d}:{minute:02d}:00Z"
    return {"bill": f"B-{max(numbers, default=0) + 1:04d}", "sold_at": sold_at, "currency": CURRENCY}


def make_bill_line(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new line of a bill held, numbered after its lines; Refusal while no bill is held, so automatic mode goes on.

    The line goes on the newest bill no line names, so each bill made gets one; when every bill
    has lines, on one drawn at random. A line belongs to the bill its `bill` field names, whatever
    its key says (a line can be moved to another bill).
    """
    bills = making.held["bills"]
    if not bills:
        raise Refusal("POS 1 holds no bill to add a line to.")
    lines = making.entries.get("bill-lines", ())
    lined = {str(line["bill"]) for line in lines}
    without_lines = [bill for bill in bills if bill not in lined]
    bill = without_lines[-1] if without_lines else rng.choice(bills)
    line = _next_line(bill, lines)
    material, name, price = rng.choice(CATALOGUE)
    return {
        "line_id": f"{bill}-{line}",
        "bill": bill,
        "line": line,
        "material": material,
        "name": name,
        "quantity": rng.randint(1, MOST_QUANTITY),
        "price": price,
    }


BILLS = EntryKind(
    name="bills",
    label="Bills",
    key="bill",
    fields=(Field("bill", "Bill"), Field("sold_at", "Sold at"), Field("currency", "Currency")),
    seeing_maker=make_bill,
)
BILL_LINES = EntryKind(
    name="bill-lines",
    label="Bill lines",
    key="line_id",
    fields=(
        Field("line_id", "Line id"),
        Field("bill", "Bill"),
        Field("line", "Line", kind="integer"),
        Field("material", "Material"),
        Field("name", "Name"),
        Field("quantity", "Quantity", kind="integer"),
        Field("price", "Price", kind="decimal"),
    ),
    seeing_maker=make_bill_line,
)
ITEMS = EntryKind(
    name="items",
    label="Items",
    key="material",
    fields=(Field("material", "Material"), Field("name", "Name"), Field("unit", "Unit")),
)
PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="material",
    fields=(Field("material", "Material"), Field("amount", "Amount", kind="decimal"), Field("currency", "Currency")),
)


def _next_line(bill: str, lines: tuple[Entry, ...]) -> int:
    """The number after those of `bill`'s lines, and after those of the keys `<bill>-<number>` taken by lines moved away."""
    numbers = [int(line["line"]) for line in lines if line["bill"] == bill]
    suffixes = (str(line["line_id"]).removeprefix(f"{bill}-") for line in lines)
    numbers += [int(suffix) for suffix in suffixes if suffix.isdigit()]
    return max(numbers, default=0) + 1
