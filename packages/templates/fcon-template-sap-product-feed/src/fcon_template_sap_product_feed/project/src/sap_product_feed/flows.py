"""The SAP product feed: SAP S/4HANA's products and selling prices, written into the shop's Postgres database.

Two flows, each on its own schedule, every 15 minutes unless an operator sets another:

- `products-feed` reads the dataset `products`, SAP's products, by SAP's change time with a
  look-back of 10 minutes, and sends each to the route `products-to-postgres`, which writes it into
  the table `products` by its number, with its till barcode (`till_barcode`).
- `prices-feed` reads the dataset `prices`, SAP's selling prices, one slice per sales area
  (`SALES_AREAS`), by SAP's day count with the same look-back, and sends them to the route
  `prices-to-postgres`, which writes the general prices into the table `prices` by SAP's price
  key, one row per validity; a price special to a customer, a price list or anything else is left
  out (`price_row`).

The hub keeps every barcode and every price as SAP gives them; only the routes pick. The
connections are "sap-erp" (SAP, through CPI) and "shop-db" (the shop's database), their values in
fcon.toml and fcon.local.toml for a local run, and set by the operator on a server. A product or a
price deleted in SAP stays in the database: a read by change time sees no deletes.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import cast

import fcon_sdk as fc
from fcon_connector_postgres import package as postgres
from fcon_connector_sap_s4_cpi import package as sap

SAP_CONNECTION = "sap-erp"
SHOP_CONNECTION = "shop-db"
SCHEDULE = "every 15m"  # the code's default: an operator changes it, and clears it back, in the catalog
LOOK_BACK = timedelta(minutes=10)  # each read starts again this long before the last one stopped
PRODUCTS_ROUTE, PRICES_ROUTE = "products-to-postgres", "prices-to-postgres"

# The sales areas whose prices are read, by the name of the slice that reads each: a sales
# organisation and a distribution channel. Add a row for each sales area of yours.
SALES_AREAS = {
    "sales-1000-10": "1000/10",
    "sales-2000-10": "2000/10",
}

# SAP's products: the package's stream reads them by SAP's change time, less 10 minutes.
products = fc.Dataset("products", source=sap.stream("products", connection=SAP_CONNECTION))

# SAP's prices, a slice per sales area; the hub sets each price's field `sales_area` to its slice's name.
prices = fc.Dataset(
    "prices",
    source=fc.Slices(
        "sales_area",
        [
            fc.Slice(name, source=sap.stream("prices", connection=SAP_CONNECTION, sales_area=area))
            for name, area in SALES_AREAS.items()
        ],
    ),
    key="PriceKey",
    change=fc.Cursor("NumberOfDaysSinceLastChange", overlap=LOOK_BACK),
)

products_to_postgres = fc.Route(
    postgres.operation("upsert", connection=SHOP_CONNECTION, table="products", key="product"), name=PRODUCTS_ROUTE
)
prices_to_postgres = fc.Route(
    postgres.operation("upsert", connection=SHOP_CONNECTION, table="prices", key="price_key"), name=PRICES_ROUTE
)

products_feed = fc.Flow("products-feed", products, to=[products_to_postgres], schedule=SCHEDULE)
prices_feed = fc.Flow("prices-feed", prices, to=[prices_to_postgres], schedule=SCHEDULE)


def till_barcode(product: Mapping[str, object]) -> object:
    """The barcode a till scans: the one SAP marks main for the base unit, else the base unit's first, else None."""
    barcodes = cast(list[Mapping[str, object]], product.get("Barcodes") or [])
    of_base_unit = [each for each in barcodes if each.get("AlternativeUnit") == product.get("BaseUnit")]
    main = [each for each in of_base_unit if each.get("IsMainGlobalTradeItemNumber") is True]
    chosen = main or of_base_unit
    return chosen[0].get("ProductStandardID") if chosen else None


def product_row(product: Mapping[str, object]) -> dict[str, object]:
    """SAP's product as a row of the table `products`."""
    return {
        "product": product.get("Product"),
        "name": product.get("ProductDescription"),
        "product_type": product.get("ProductType"),
        "product_group": product.get("ProductGroup"),
        "base_unit": product.get("BaseUnit"),
        "barcode": till_barcode(product),
    }


@products_to_postgres.transform
def _send_product(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The product's row, for the products' route; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=product_row(change.record))


def price_row(price: Mapping[str, object]) -> dict[str, object]:
    """SAP's price, one validity of it, as a row of the table `prices`; the amount is per the quantity (349.00 per 1 PC)."""
    return {
        "price_key": price.get("PriceKey"),
        "product": price.get("Material"),
        "sales_organization": price.get("SalesOrganization"),
        "distribution_channel": price.get("DistributionChannel"),
        "valid_from": price.get("ConditionValidityStartDate"),
        "valid_to": price.get("ConditionValidityEndDate"),
        "amount": price.get("ConditionRateValue"),
        "per_quantity": price.get("ConditionQuantity"),
        "quantity_unit": price.get("ConditionQuantityUnit"),
        "currency": price.get("ConditionCurrency"),
    }


@prices_to_postgres.transform
def _send_price(change: fc.Change, ctx: fc.Context) -> fc.Change | fc.SkipType:
    """The general price's row, for the prices' route; a special price left out; a delete as it is."""
    if change.record is None:
        return change
    if change.record.get("SpecialFor"):  # for a customer, a price list, a blocked price: not the general one
        return fc.Skip
    return replace(change, record=price_row(change.record))
