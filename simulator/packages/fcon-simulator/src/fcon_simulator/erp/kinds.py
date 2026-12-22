"""ERP 1's kinds of entry: products and prices (design decisions 2 and 3, issue 132).

Each kind is one of the ERP's OData V2 entity sets flattened to one kind of entry, its fields named as
the ERP names them: a product (`A_Product`, its English description flattened in from
`to_Description`) and a price (`A_SlsPrcgCndnRecdValidity`, its rate and currency flattened in
from its condition record). Automatic mode's makers number new products and prices after those
held and price products held, valid from today up to MAX_DAYS_AHEAD days ahead, from the seed.
"""

import random
import re
from collections.abc import Iterable
from datetime import timedelta

from fcon_simulator.kit import EntryKind, Field, Making, Refusal

NO_END = "9999-12-31"  # the ERP's validity end for a price with no end
MAX_DAYS_AHEAD = 30  # how far ahead a made price may start (the issue: valid from today or a future date)
PRODUCT_NUMBER = re.compile(r"FG-([0-9]{1,9})")  # the starting set's product numbers, FG-1001 and on
RECORD_NUMBER = re.compile(r"[0-9]{1,10}")  # a condition record, ten digits as the ERP writes it
FIRST_NUMBER = 1000  # made numbers start after this when none is held
FIRST_WORDS = ("Travel", "Barista", "Cold brew", "Pour-over", "Dual boiler", "Compact")
SECOND_WORDS = ("kettle", "tamper", "scale", "carafe", "dripper", "grinder")


def make_product(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new finished product, numbered after the products held, with a made-up description."""
    number = _next_number(making.held["products"], PRODUCT_NUMBER)
    return {
        "Product": f"FG-{number}",
        "ProductType": "FERT",
        "BaseUnit": "PC",
        "ProductGroup": "COFFEE",
        "ProductDescription": f"{rng.choice(FIRST_WORDS)} {rng.choice(SECOND_WORDS)}",
    }


def make_price(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new price in rupees for a product held, valid from today or up to MAX_DAYS_AHEAD days ahead, with no end.

    Refused while no product is held: a price is always a product's.
    """
    products = making.held["products"]
    if not products:
        raise Refusal("A price needs a product: ERP 1 holds no product to price.")
    starts = making.today + timedelta(days=rng.randint(0, MAX_DAYS_AHEAD))
    return {
        "ConditionRecord": f"{_next_number(making.held['prices'], RECORD_NUMBER):010d}",
        "Material": rng.choice(products),
        "ConditionType": "PPR0",
        "ConditionRateValue": f"{rng.randint(500, 99_900) / 100:.2f}",
        "ConditionCurrency": "INR",
        "ConditionValidityStartDate": starts.isoformat(),
        "ConditionValidityEndDate": NO_END,
    }


def _next_number(keys: Iterable[str], pattern: re.Pattern[str]) -> int:
    """The number after the highest that `keys` written in `pattern` hold, else after FIRST_NUMBER."""
    numbers = [int(found.group(found.lastindex or 0)) for key in keys if (found := pattern.fullmatch(key))]
    return max(numbers, default=FIRST_NUMBER) + 1


PRODUCTS = EntryKind(
    name="products",
    label="Products",
    key="Product",
    fields=(
        Field("Product", "Product"),
        Field("ProductType", "Product type"),
        Field("BaseUnit", "Base unit"),
        Field("ProductGroup", "Product group"),
        Field("ProductDescription", "Description"),
    ),
    seeing_maker=make_product,
)
PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="ConditionRecord",
    fields=(
        Field("ConditionRecord", "Condition record"),
        Field("Material", "Product"),
        Field("ConditionType", "Condition type"),
        Field("ConditionRateValue", "Amount", kind="decimal"),
        Field("ConditionCurrency", "Currency"),
        Field("ConditionValidityStartDate", "Valid from", kind="date"),
        Field("ConditionValidityEndDate", "Valid to", kind="date"),
    ),
    seeing_maker=make_price,
)
