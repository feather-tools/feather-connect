"""The tests of the SAP product feed, with simulated SAP records and the flow library's test kit: `fcon test` runs them.

The records are shaped as the SAP S4 CPI connector package gives them, in SAP's names; the shop's
database is a memory destination per route, keeping each key's latest row as the Postgres
package's `upsert` does.
"""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

from copy_sap_product_feed.flows import (
    PRICES_ROUTE,
    PRODUCTS_ROUTE,
    SALES_AREAS,
    prices,
    prices_feed,
    products_feed,
    till_barcode,
)

import fcon_sdk as fc
from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource

FOREVER = date(9999, 12, 31)


def sap_product(
    name: str = "Espresso machine", *, changed: str = "2026-12-01T10:00:00+00:00", **fields: object
) -> dict[str, object]:
    """FG-1001 as SAP gives it, with its barcode for the base unit, unless `fields` say otherwise."""
    return {
        "Product": "FG-1001",
        "ProductType": "FERT",
        "BaseUnit": "PC",
        "ProductGroup": "L001",
        "LastChangeDateTime": changed,
        "ProductDescription": name,
        "Barcodes": [barcode("8900000010011", main=True)],
        "SalesAreas": [{"SalesOrganization": "1000", "DistributionChannel": "10", "ProductSalesStatus": ""}],
        "SalesTaxes": [],
        **fields,
    }


def barcode(number: str, unit: str = "PC", *, main: bool = False) -> dict[str, object]:
    """One of a product's barcodes, for a unit of measure, marked main for that unit or not."""
    return {"AlternativeUnit": unit, "ProductStandardID": number, "IsMainGlobalTradeItemNumber": main}


def sap_price(
    amount: str,
    area: str = "1000/10",
    start: date = date(2026, 1, 1),
    end: date = FOREVER,
    special: dict[str, str] | None = None,
) -> dict[str, object]:
    """A price of FG-1001 as SAP gives it: general, unless `special` names what it is for (a customer)."""
    organization, channel = area.split("/")
    special = special or {}
    key = f"FG-1001|{organization}|{channel}|PPR0|{start.isoformat()}"
    return {
        "PriceKey": key + "".join(f"|{field}={value}" for field, value in special.items()),
        "Material": "FG-1001",
        "SalesOrganization": organization,
        "DistributionChannel": channel,
        "ConditionType": "PPR0",
        "ConditionValidityStartDate": start,
        "ConditionValidityEndDate": end,
        "ConditionRateValue": Decimal(amount),
        "ConditionCurrency": "INR",
        "ConditionQuantity": Decimal(1),
        "ConditionQuantityUnit": "PC",
        "ConditionIsDeleted": False,
        "ConditionRecord": "0000000001",
        "SpecialFor": special,
    }


class SalesAreaSource(MemorySource):
    """Simulated SAP prices read one slice at a time, each slice its own sales area's, as the SAP package reads them."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        """The memory source's blocks, keeping the prices of the slice's sales area."""
        assert partition is not None
        area = SALES_AREAS[str(partition.values["sales_area"])]
        for block in super().read(ctx, pos, partition):
            kept = [
                each for each in block.records if f"{each['SalesOrganization']}/{each['DistributionChannel']}" == area
            ]
            yield fc.Block(tuple(kept), cursor=block.cursor, deletes=block.deletes, last=block.last)


def sent_products(fcon_engine: MemoryEngine, *records: dict[str, object]) -> list[dict[str, object]]:
    """What the products' route sends the shop's database for these SAP products, in one run."""
    source = MemorySource(records, key="Product", cursor="LastChangeDateTime")
    result = fcon_engine.run(
        products_feed, sources={"products": source}, destinations={PRODUCTS_ROUTE: MemoryDestination(PRODUCTS_ROUTE)}
    )
    return [dict(change.record or {}) for change in result.received(PRODUCTS_ROUTE)]


def sent_prices(fcon_engine: MemoryEngine, *records: dict[str, object]) -> list[dict[str, object]]:
    """What the prices' route sends the shop's database for these SAP prices, in one run."""
    source = SalesAreaSource(records, key="PriceKey")
    result = fcon_engine.run(
        prices_feed, sources={"prices": source}, destinations={PRICES_ROUTE: MemoryDestination(PRICES_ROUTE)}
    )
    return [dict(change.record or {}) for change in result.received(PRICES_ROUTE)]


def test_a_product_reaches_the_shop_as_a_row_of_its_columns(fcon_engine: MemoryEngine) -> None:
    assert sent_products(fcon_engine, sap_product()) == [
        {
            "product": "FG-1001",
            "name": "Espresso machine",
            "product_type": "FERT",
            "product_group": "L001",
            "base_unit": "PC",
            "barcode": "8900000010011",
        }
    ]


def test_a_changed_product_is_written_again_under_its_number(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([sap_product()], key="Product", cursor="LastChangeDateTime")
    shop = MemoryDestination(PRODUCTS_ROUTE)
    fcon_engine.run(products_feed, sources={"products": source}, destinations={PRODUCTS_ROUTE: shop})
    source.put(sap_product("Espresso machine, steel", changed="2026-12-02T09:00:00+00:00"))
    fcon_engine.run(products_feed, sources={"products": source}, destinations={PRODUCTS_ROUTE: shop})
    assert [(row["product"], row["name"]) for row in shop.records.values()] == [("FG-1001", "Espresso machine, steel")]


def test_the_till_barcode_is_the_base_units_main_one() -> None:
    product = sap_product(
        Barcodes=[
            barcode("8900000010028"),
            barcode("8900000099999", "BOX", main=True),
            barcode("8900000010011", main=True),
        ]
    )
    assert till_barcode(product) == "8900000010011"


def test_without_a_main_one_the_till_barcode_is_the_base_units_first() -> None:
    product = sap_product(
        Barcodes=[barcode("8900000099999", "BOX", main=True), barcode("8900000010028"), barcode("8900000010035")]
    )
    assert till_barcode(product) == "8900000010028"


def test_a_product_without_a_barcode_for_its_base_unit_has_no_till_barcode() -> None:
    assert till_barcode(sap_product(Barcodes=[barcode("8900000099999", "BOX", main=True)])) is None


def test_a_general_price_reaches_the_shop_as_a_row_of_its_columns(fcon_engine: MemoryEngine) -> None:
    assert sent_prices(fcon_engine, sap_price("349.00", end=date(2029, 12, 31))) == [
        {
            "price_key": "FG-1001|1000|10|PPR0|2026-01-01",
            "product": "FG-1001",
            "sales_organization": "1000",
            "distribution_channel": "10",
            "valid_from": date(2026, 1, 1),
            "valid_to": date(2029, 12, 31),
            "amount": Decimal("349.00"),
            "per_quantity": Decimal(1),
            "quantity_unit": "PC",
            "currency": "INR",
        }
    ]


def test_a_price_special_to_a_customer_is_left_out(fcon_engine: MemoryEngine) -> None:
    sent = sent_prices(fcon_engine, sap_price("349.00"), sap_price("319.00", special={"Customer": "4711"}))
    assert [row["amount"] for row in sent] == [Decimal("349.00")]


def test_every_validity_of_a_general_price_is_its_own_row(fcon_engine: MemoryEngine) -> None:
    sent = sent_prices(
        fcon_engine,
        sap_price("349.00", end=date(2029, 12, 31)),
        sap_price("369.00", start=date(2030, 1, 1)),
    )
    assert [(row["valid_from"], row["valid_to"], row["amount"]) for row in sent] == [
        (date(2026, 1, 1), date(2029, 12, 31), Decimal("349.00")),
        (date(2030, 1, 1), FOREVER, Decimal("369.00")),
    ]


def test_each_sales_area_is_read_by_a_slice_of_its_own() -> None:
    assert prices.table is not None
    read = {row.name: getattr(row.source, "sales_area", None) for row in prices.table.rows}
    assert read == {"sales-1000-10": "1000/10", "sales-2000-10": "2000/10"}


def test_the_prices_of_every_sales_area_reach_the_shop(fcon_engine: MemoryEngine) -> None:
    sent = sent_prices(fcon_engine, sap_price("349.00"), sap_price("339.00", "2000/10"))
    assert sorted((row["sales_organization"], row["amount"]) for row in sent) == [
        ("1000", Decimal("349.00")),
        ("2000", Decimal("339.00")),
    ]


def test_both_flows_run_every_15_minutes_unless_an_operator_says_otherwise() -> None:
    assert (products_feed.schedule, prices_feed.schedule) == ("every 15m", "every 15m")
