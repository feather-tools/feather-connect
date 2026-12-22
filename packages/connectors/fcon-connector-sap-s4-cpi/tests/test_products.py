"""The stream "products": read by change time, listed, fetched by number, each a record in SAP's names (design 2).

Spec: sap-s4-cpi-connector, "Products are read with their name, barcode, sales areas and tax",
"Only what changed since the last read is read again" and "Every product and price can be listed".
"""

from datetime import UTC, datetime
from typing import cast

from fcon_connector_sap_s4_cpi import package
from fcon_connector_sap_s4_cpi.paging import TOP
from fcon_sdk.changes import Block
from fcon_sdk.connectors import Context
from fcon_sdk.values import Deleted, Position

from .conftest import NOW, Call, FakeContext, MakeContext, odata

PRODUCTS = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
EXPAND = "to_Description,to_SalesDelivery,to_ProductSalesTax,to_ProductUnitsOfMeasure/to_InternationalArticleNumber"
CHANGED = "/Date(1766221800000+0000)/"  # 2025-12-20T09:10:00Z


def _results(*rows: dict[str, object]) -> dict[str, object]:
    return {"results": list(rows)}


def _barcode(unit: str, number: str, main: bool) -> dict[str, object]:
    """A barcode of a product's record: its unit, its number, whether SAP marks it that unit's main one."""
    return {"AlternativeUnit": unit, "ProductStandardID": number, "IsMainGlobalTradeItemNumber": main}


def espresso_machine(**changed: object) -> dict[str, object]:
    """FG-1001 as SAP's A_Product answers it, expanded: two names, two sales areas, one tax, two barcodes."""
    return {
        "__metadata": {"type": "API_PRODUCT_SRV.A_ProductType"},
        "Product": "FG-1001",
        "ProductType": "FERT",
        "BaseUnit": "EA",
        "ProductGroup": "L001",
        "LastChangeDateTime": CHANGED,
        "to_Description": _results(
            {"Product": "FG-1001", "Language": "DE", "ProductDescription": "Espressomaschine"},
            {"Product": "FG-1001", "Language": "EN", "ProductDescription": "Espresso machine"},
        ),
        "to_SalesDelivery": _results(
            {
                "ProductSalesOrg": "1000",
                "ProductDistributionChnl": "10",
                "ProductSalesStatus": "",
                "IsMarkedForDeletion": False,
            },
            {
                "ProductSalesOrg": "2000",
                "ProductDistributionChnl": "10",
                "ProductSalesStatus": "02",
                "IsMarkedForDeletion": False,
            },
        ),
        "to_ProductSalesTax": _results({"Country": "IN", "TaxCategory": "JOIG", "TaxClassification": "1"}),
        "to_ProductUnitsOfMeasure": _results(
            {
                "AlternativeUnit": "EA",
                "to_InternationalArticleNumber": _results(
                    {"ProductStandardID": "8900000010028", "IsMainGlobalTradeItemNumber": False},
                    {"ProductStandardID": "8900000010011", "IsMainGlobalTradeItemNumber": True},
                ),
            }
        ),
    } | changed


def _at(time: str, language: str = "EN") -> Position:
    """A read's position at `time`, for the names' language."""
    return {"at": time, "of": language}


def _read(ctx: FakeContext) -> list[Block]:
    return list(package.stream("products", connection="shop-erp").read(cast(Context, ctx), None))


def test_a_product_is_read_with_its_name_barcode_sales_areas_and_tax(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine()]))

    [block] = _read(ctx)

    assert block.records == (
        {
            "Product": "FG-1001",
            "ProductType": "FERT",
            "BaseUnit": "EA",
            "ProductGroup": "L001",
            "LastChangeDateTime": datetime(2025, 12, 20, 9, 10, tzinfo=UTC),
            "ProductDescription": "Espresso machine",
            "Barcodes": [_barcode("EA", "8900000010011", True), _barcode("EA", "8900000010028", False)],
            "SalesAreas": [
                {
                    "SalesOrganization": "1000",
                    "DistributionChannel": "10",
                    "ProductSalesStatus": "",
                    "IsMarkedForDeletion": False,
                },
                {
                    "SalesOrganization": "2000",
                    "DistributionChannel": "10",
                    "ProductSalesStatus": "02",
                    "IsMarkedForDeletion": False,
                },
            ],
            "SalesTaxes": [{"Country": "IN", "TaxCategory": "JOIG", "TaxClassification": "1"}],
        },
    )


def test_a_product_is_read_with_its_related_records_expanded(context: MakeContext):
    ctx = context(lambda _: odata([]))

    _read(ctx)

    assert ctx.http.calls[0].path == PRODUCTS and ctx.http.calls[0].query["$expand"] == EXPAND


def test_the_name_is_in_the_connections_language(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine()]), language="DE")

    [block] = _read(ctx)

    assert block.records[0]["ProductDescription"] == "Espressomaschine"


def test_a_product_without_a_name_in_that_language_has_none(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine()]), language="FR")

    [block] = _read(ctx)

    assert block.records[0]["ProductDescription"] is None


def test_every_barcode_is_read_with_its_unit_though_two_units_each_have_a_main_one(context: MakeContext):
    def unit(name: str, barcode: str) -> dict[str, object]:
        main: dict[str, object] = {"ProductStandardID": barcode, "IsMainGlobalTradeItemNumber": True}
        return {"AlternativeUnit": name, "to_InternationalArticleNumber": _results(main)}

    units = _results(unit("CS", "8900000019991"), unit("EA", "8900000010011"))
    ctx = context(lambda _: odata([espresso_machine(to_ProductUnitsOfMeasure=units)]))

    [block] = _read(ctx)

    assert block.records[0]["Barcodes"] == [
        _barcode("CS", "8900000019991", True),
        _barcode("EA", "8900000010011", True),
    ]


def test_related_records_in_another_order_give_the_same_product(context: MakeContext):
    machine = espresso_machine()
    turned = {
        name: _results(*reversed(cast(dict[str, list[dict[str, object]]], given)["results"]))
        for name, given in machine.items()
        if name.startswith("to_")
    }

    [as_given] = _read(context(lambda _: odata([machine])))
    [as_turned] = _read(context(lambda _: odata([machine | turned])))

    assert as_turned.records == as_given.records


def test_a_product_without_a_barcode_has_none(context: MakeContext):
    units = _results({"AlternativeUnit": "EA", "to_InternationalArticleNumber": _results()})
    ctx = context(lambda _: odata([espresso_machine(to_ProductUnitsOfMeasure=units)]))

    [block] = _read(ctx)

    assert block.records[0]["Barcodes"] == []


def test_a_product_with_no_related_records_has_none(context: MakeContext):
    ctx = context(
        lambda _: odata(
            [
                espresso_machine(
                    to_Description=_results(), to_SalesDelivery=_results(), to_ProductUnitsOfMeasure=_results()
                )
            ]
        )
    )

    [block] = _read(ctx)

    record = block.records[0]
    assert (record["ProductDescription"], record["Barcodes"], record["SalesAreas"]) == (None, [], [])


def test_a_product_sap_gives_no_change_time_has_none(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine(LastChangeDateTime=None)]))

    [block] = _read(ctx)

    assert block.records[0]["LastChangeDateTime"] is None


def test_a_first_read_asks_every_product_by_number(context: MakeContext):
    ctx = context(lambda _: odata([]))

    _read(ctx)

    [call] = ctx.http.calls
    assert ("$filter" in call.query, call.query["$orderby"]) == (False, "Product")


def test_a_first_reads_last_block_is_at_the_greatest_change_time_seen(context: MakeContext):
    later = "/Date(1766221860000+0000)/"  # 2025-12-20T09:11:00Z, on the first page
    first = [espresso_machine(Product=f"P-{each:04d}", LastChangeDateTime=CHANGED) for each in range(TOP)]
    first[5] = espresso_machine(Product="P-0005", LastChangeDateTime=later)
    pages = {None: first, f"Product gt 'P-{TOP - 1:04d}'": [espresso_machine(Product="P-9999")]}
    ctx = context(lambda call: odata(pages[call.query.get("$filter")]))

    found = _read(ctx)

    assert [(block.cursor, block.last) for block in found] == [(None, False), (_at("2025-12-20T09:11:00+00:00"), True)]


def test_a_first_reads_position_is_never_past_when_it_began(context: MakeContext):
    while_reading = "/Date(1797757800000+0000)/"  # 2026-12-20T09:10:00Z, ten minutes after the tests' clock
    ctx = context(lambda _: odata([espresso_machine(LastChangeDateTime=while_reading)]))

    [block] = _read(ctx)

    assert block.cursor == _at(NOW.isoformat())


def test_a_read_in_another_language_than_the_last_reads_every_product_again(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine()]), language="DE")

    [block] = list(
        package.stream("products", connection="shop-erp").read(
            cast(Context, ctx), _at("2025-12-20T09:00:00+00:00", "EN")
        )
    )

    assert "$filter" not in ctx.http.calls[0].query
    assert block.cursor == _at("2025-12-20T09:10:00+00:00", "DE")


def test_a_read_from_a_position_is_by_change_time_at_the_last_products(context: MakeContext):
    ctx = context(lambda call: odata([] if "CreationDate" in call.query["$filter"] else [espresso_machine()]))

    [block] = list(
        package.stream("products", connection="shop-erp").read(cast(Context, ctx), _at("2025-12-20T09:00:00+00:00"))
    )

    assert (block.cursor, block.last) == (_at("2025-12-20T09:10:00+00:00"), True)
    assert ctx.http.calls[-1].query["$orderby"] == "LastChangeDateTime,Product"


def test_a_product_made_since_and_never_changed_is_read_though_it_has_no_change_time(context: MakeContext):
    made = espresso_machine(Product="FG-2001", LastChangeDateTime=None)
    ctx = context(lambda call: odata([made] if "CreationDate" in call.query["$filter"] else []))
    began = _at("2025-12-20T00:05:00+00:00")  # ten minutes before it is still the 19th

    first, last = package.stream("products", connection="shop-erp").read(cast(Context, ctx), began)

    assert ([record["Product"] for record in first.records], first.cursor, first.last) == (["FG-2001"], began, False)
    assert last == Block([], began, last=True)
    assert (ctx.http.calls[0].query["$filter"], ctx.http.calls[0].query["$orderby"]) == (
        "CreationDate ge datetime'2025-12-18T00:00:00'",  # a day earlier: SAP counts days in its own time zone
        "Product",
    )


def test_a_first_read_of_products_with_no_change_time_has_no_position(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine(LastChangeDateTime=None)]))

    [block] = _read(ctx)

    assert (block.cursor, block.last) == (None, True)


def test_the_products_are_listed_by_number(context: MakeContext):
    ctx = context(lambda _: odata([espresso_machine()]))

    [block] = list(package.stream("products", connection="shop-erp").list_all(cast(Context, ctx)))

    assert [record["Product"] for record in block.records] == ["FG-1001"]
    assert ctx.http.calls[0].query["$orderby"] == "Product"


def _sap_by_number(call: Call):
    found = call.query["$filter"] == "Product eq 'FG-1001'"
    return odata([espresso_machine()] if found else [])


def test_a_product_is_fetched_by_its_number_in_a_filter(context: MakeContext):
    ctx = context(_sap_by_number)

    [block] = list(package.stream("products", connection="shop-erp").fetch(cast(Context, ctx), ["FG-1001"]))

    assert [record["Product"] for record in block.records] == ["FG-1001"]
    [call] = ctx.http.calls
    assert (call.path, call.query["$filter"], call.query["$expand"]) == (PRODUCTS, "Product eq 'FG-1001'", EXPAND)


def test_a_product_sap_no_longer_has_is_deleted(context: MakeContext):
    ctx = context(_sap_by_number)

    [block] = list(package.stream("products", connection="shop-erp").fetch(cast(Context, ctx), ["FG-9999"]))

    assert (block.records, block.deletes, block.last) == ((), (Deleted("FG-9999"),), True)


def test_a_number_with_a_quote_is_fetched_with_the_quote_doubled(context: MakeContext):
    ctx = context(_sap_by_number)

    list(package.stream("products", connection="shop-erp").fetch(cast(Context, ctx), ["O'B"]))

    assert ctx.http.calls[0].query["$filter"] == "Product eq 'O''B'"


def test_a_key_that_reaches_for_another_api_stays_in_the_filter(context: MakeContext):
    key = "x')/../../API_BUSINESS_PARTNER/A_BusinessPartner('"
    ctx = context(_sap_by_number)

    list(package.stream("products", connection="shop-erp").fetch(cast(Context, ctx), [key]))

    assert ctx.http.calls[0].path == PRODUCTS
