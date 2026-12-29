"""ERP 1's kinds of entry: the materials and prices it serves, the sales it is sent (light-simulator, task 3.2).

A material is keyed by its material number; a price is the one current price of a material, in
rupees; a sale is kept by bill number, with the count of its lines, and each of its lines as a
sale line keyed `<bill>-<line>` (an entry holds no list; sales.py keeps the two together).
Automatic mode's makers number a new
material after the FG- materials held, and price a material held, one without a price first, from
the seeded random numbers.
"""

import random
import re
from decimal import Decimal

from fcon_simulator.kit import EntryKind, Field, Making, Refusal

CURRENCY = "INR"  # every amount is in rupees
UNIT = "PC"  # a made material is sold by the piece
MATERIAL_NUMBER = re.compile(r"FG-([0-9]{1,9})")  # FG-1001 and on: the numbers made materials take
FIRST_NUMBER = 1000  # made materials are numbered after this when none is held
FIRST_WORDS = ("Travel", "Barista", "Cold brew", "Pour-over", "Compact", "Iced")
SECOND_WORDS = ("kettle", "tamper", "scale", "carafe", "dripper", "tea")
LOWEST_PAISE, HIGHEST_PAISE = 1_000, 99_900  # a made price: from 10.00 to 999.00 rupees


def make_material(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new material, numbered after the FG- materials held, with a made-up name."""
    numbers = [int(found.group(1)) for key in making.held["materials"] if (found := MATERIAL_NUMBER.fullmatch(key))]
    number = max(numbers, default=FIRST_NUMBER) + 1
    return {"material": f"FG-{number}", "name": f"{rng.choice(FIRST_WORDS)} {rng.choice(SECOND_WORDS)}", "unit": UNIT}


def make_price(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A price for a material held, in rupees; Refusal while no material is held, so automatic mode goes on.

    The material is one without a price, so the price is new; when every material has one, any
    material, and automatic mode leaves the price out as one it holds already.
    """
    materials = making.held["materials"]
    if not materials:
        raise Refusal("ERP 1 holds no material to price.")
    unpriced = [material for material in materials if material not in making.held["prices"]]
    amount = Decimal(rng.randint(LOWEST_PAISE, HIGHEST_PAISE)) / 100
    return {"material": rng.choice(unpriced or materials), "amount": f"{amount:.2f}", "currency": CURRENCY}


MATERIALS = EntryKind(
    name="materials",
    label="Materials",
    key="material",
    fields=(Field("material", "Material"), Field("name", "Name"), Field("unit", "Unit")),
    seeing_maker=make_material,
)
PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="material",
    fields=(Field("material", "Material"), Field("amount", "Amount", kind="decimal"), Field("currency", "Currency")),
    seeing_maker=make_price,
)
SALES = EntryKind(
    name="sales",
    label="Sales",
    key="bill",
    fields=(
        Field("bill", "Bill"),
        Field("sold_at", "Sold at"),
        Field("currency", "Currency"),
        Field("total", "Total", kind="decimal"),
        Field("lines", "Lines", kind="integer"),
    ),
)
SALE_LINES = EntryKind(
    name="sale-lines",
    label="Sale lines",
    key="line_id",
    fields=(
        Field("line_id", "Line id"),
        Field("bill", "Bill"),
        Field("line", "Line", kind="integer"),
        Field("material", "Material"),
        Field("quantity", "Quantity", kind="integer"),
        Field("price", "Price", kind="decimal"),
        Field("amount", "Amount", kind="decimal"),
    ),
)
