"""ERP 1's kinds of entry: products and prices (design decisions 2 and 3, issue 132; issue 124, decision 10).

Each kind is one of the ERP's OData V2 entity sets flattened to one kind of entry, its fields named as
the ERP names them: a product (`A_Product`, with flat fields its related records are built from:
its English description, its barcode, its sales areas and its tax classification, related.py) and
a price (`A_SlsPrcgCndnRecdValidity` in one sales area, for every customer or one, its rate and
currency flattened in from its condition record). Automatic mode's makers number new products and prices after those held, sell a
new product in FIRST_SALES_AREA with a valid barcode, and price products held there, valid from
today up to MAX_DAYS_AHEAD days ahead, from the seed. An entry a state file saved before issue 124
gave products their barcode, sales areas and tax, and prices their sales area, takes them as made
entries do.
"""

import random
import re
from collections.abc import Iterable, Mapping
from datetime import timedelta

from fcon_simulator.kit import EntryKind, Field, Making, Refusal

NO_END = "9999-12-31"  # the ERP's validity end for a price with no end
MAX_DAYS_AHEAD = 30  # how far ahead a made price may start (the issue: valid from today or a future date)
PRODUCT_NUMBER = re.compile(r"FG-([0-9]{1,9})")  # the starting set's product numbers, FG-1001 and on
RECORD_NUMBER = re.compile(r"[0-9]{1,10}")  # a condition record, ten digits as the ERP writes it
FIRST_NUMBER = 1000  # made numbers start after this when none is held
FIRST_SALES_AREA = ("1000", "10")  # the sales organisation and distribution channel made entries are in
BARCODE_PREFIX = "8900"  # a made barcode: this, the product's number in eight digits, a check digit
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
        "GlobalTradeItemNumber": ean13(f"{BARCODE_PREFIX}{number:08d}"),
        "SalesAreas": "/".join(FIRST_SALES_AREA),
        "TaxClassification": "1",
        "ProductDescription": f"{rng.choice(FIRST_WORDS)} {rng.choice(SECOND_WORDS)}",
    }


def product_saved_before(values: Mapping[str, object]) -> dict[str, object]:
    """What a product saved before issue 124 lacks: a barcode made from its number, sold in FIRST_SALES_AREA, taxed fully.

    A product whose key is not FG-<number> gets the barcode of number 0.
    """
    found = PRODUCT_NUMBER.fullmatch(str(values.get("Product", "")))
    number = int(found.group(1)) if found else 0
    return {
        "GlobalTradeItemNumber": ean13(f"{BARCODE_PREFIX}{number:08d}"),
        "SalesAreas": "/".join(FIRST_SALES_AREA),
        "TaxClassification": "1",
    }


def price_saved_before(_values: Mapping[str, object]) -> dict[str, object]:
    """What a price saved before issue 124 lacks: its sales area, FIRST_SALES_AREA."""
    return {"SalesOrganization": FIRST_SALES_AREA[0], "DistributionChannel": FIRST_SALES_AREA[1]}


def ean13(twelve_digits: str) -> str:
    """A barcode (EAN-13): the twelve digits and their check digit, the digits weighed 1, 3, 1, 3 and on."""
    weighted = sum(int(digit) * (3 if place % 2 else 1) for place, digit in enumerate(twelve_digits))
    return twelve_digits + str((10 - weighted % 10) % 10)


def make_price(rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A new price in rupees in FIRST_SALES_AREA for a product held, valid from today up to MAX_DAYS_AHEAD days ahead, with no end.

    Refused while no product is held: a price is always a product's.
    """
    products = making.held["products"]
    if not products:
        raise Refusal("A price needs a product: ERP 1 holds no product to price.")
    starts = making.today + timedelta(days=rng.randint(0, MAX_DAYS_AHEAD))
    return {
        "ConditionRecord": f"{_next_number(making.held['prices'], RECORD_NUMBER):010d}",
        "Material": rng.choice(products),
        "SalesOrganization": FIRST_SALES_AREA[0],
        "DistributionChannel": FIRST_SALES_AREA[1],
        "Customer": "",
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
        Field("GlobalTradeItemNumber", "Barcode"),
        Field("SalesAreas", "Sales areas"),  # "1000/10, 2000/10:02": a sales status after the colon
        Field("TaxClassification", "Tax classification"),
        Field("ProductDescription", "Description"),
    ),
    seeing_maker=make_product,
    saved_before=product_saved_before,
)
PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="ConditionRecord",
    fields=(
        Field("ConditionRecord", "Condition record"),
        Field("Material", "Product"),
        Field("SalesOrganization", "Sales organisation"),
        Field("DistributionChannel", "Distribution channel"),
        Field("Customer", "Customer", optional=True),  # a customer's own price; empty for the general one
        Field("ConditionType", "Condition type"),
        Field("ConditionRateValue", "Amount", kind="decimal"),
        Field("ConditionCurrency", "Currency"),
        Field("ConditionValidityStartDate", "Valid from", kind="date"),
        Field("ConditionValidityEndDate", "Valid to", kind="date"),
    ),
    seeing_maker=make_price,
    saved_before=price_saved_before,
)
