"""The stream "prices": SAP's selling prices of one condition type, by sales area, fetched by their five-part key.

Spec: sap-s4-cpi-connector, "Prices are the selling prices of one condition type", "Each sales
area's prices can be read apart", "A price SAP pushes is read at once" and "Every product and
price can be listed"; design decisions 2, 3b, 6 and 9; design.md, Threats (a forged push's key).
"""

from datetime import date
from decimal import Decimal
from typing import cast

import pytest

from fcon_connector_sap_s4_cpi import package
from fcon_connector_sap_s4_cpi.paging import TOP
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Block, Fail
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Position

from .conftest import NOW, Call, FakeContext, MakeContext, odata

SERVICE = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV"
RECORDS = f"{SERVICE}/A_SlsPrcgConditionRecord"
VALIDITIES = f"{SERVICE}/A_SlsPrcgCndnRecdValidity"
KEY = "FG-1001|1000|10|PPR0|2030-01-01"
ON_NOW: Position = {"at": NOW.isoformat(), "of": "PPR0"}  # where a read that began at the tests' clock ends
# A position: ten minutes before it is still 18 December.
TWO_DAYS_AGO: Position = {"at": "2026-12-18T09:00:00+00:00", "of": "PPR0"}
CHANGED_LATELY = "ConditionType eq 'PPR0' and NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange le 3"
CREATED_LATELY = "ConditionType eq 'PPR0' and CreationDate ge datetime'2026-12-17T00:00:00'"


def validity_2030(**changed: object) -> dict[str, object]:
    """FG-1001's PPR0 validity from 2030 in 1000/10, as SAP answers it."""
    return {
        "__metadata": {"type": "API_SLSPRICINGCONDITIONRECORD_SRV.A_SlsPrcgCndnRecdValidityType"},
        "ConditionRecord": "0000001002",
        "ConditionType": "PPR0",
        "Material": "FG-1001",
        "SalesOrganization": "1000",
        "DistributionChannel": "10",
        "ConditionValidityStartDate": "/Date(1893456000000)/",
        "ConditionValidityEndDate": "/Date(253402214400000)/",
    } | changed


def record_1002(*validities: dict[str, object], number: str = "0000001002") -> dict[str, object]:
    """Condition record 1002, 369.00 INR, as SAP answers it, its validities expanded (2030's unless given)."""
    return {
        "__metadata": {"type": "API_SLSPRICINGCONDITIONRECORD_SRV.A_SlsPrcgConditionRecordType"},
        "ConditionRecord": number,
        "ConditionType": "PPR0",
        "ConditionRateValue": "369.00",
        "ConditionCurrency": "INR",
        "ConditionQuantity": "100",
        "ConditionQuantityUnit": "PC",
        "ConditionIsDeleted": False,
        "CreationDate": "/Date(1766188800000)/",
        "to_SlsPrcgCndnRecdValidity": {"results": list(validities) or [validity_2030()]},
    }


def _prices(**options: object) -> Source:
    return package.stream("prices", connection="shop-erp", **options)


def _read(ctx: FakeContext, pos: Position = None, **options: object) -> list[Block]:
    return list(_prices(**options).read(cast(Context, ctx), pos))


def _by_filter(pages: dict[str | None, list[dict[str, object]]]):
    def answer(call: Call) -> WebAnswer:
        return odata(pages.get(call.query.get("$filter"), []))

    return answer


def test_a_price_is_read_with_its_key_amount_currency_and_days(context: MakeContext):
    ctx = context(lambda _: odata([record_1002()]), name="prices")

    [block] = _read(ctx)

    assert block.records == (
        {
            "PriceKey": KEY,
            "Material": "FG-1001",
            "SalesOrganization": "1000",
            "DistributionChannel": "10",
            "ConditionType": "PPR0",
            "ConditionValidityStartDate": date(2030, 1, 1),
            "ConditionValidityEndDate": date(9999, 12, 31),
            "ConditionRateValue": Decimal("369.00"),
            "ConditionCurrency": "INR",
            "ConditionQuantity": Decimal(100),
            "ConditionQuantityUnit": "PC",
            "ConditionIsDeleted": False,
            "ConditionRecord": "0000001002",
            "SpecialFor": {},
        },
    )


def test_a_condition_record_without_a_quantity_gives_a_price_without_one(context: MakeContext):
    record = record_1002() | {"ConditionQuantity": None}
    ctx = context(lambda _: odata([record]), name="prices")

    [block] = _read(ctx)

    assert block.records[0]["ConditionQuantity"] is None


def test_each_validity_of_a_condition_record_is_a_price(context: MakeContext):
    later = validity_2030(ConditionValidityStartDate="/Date(1924992000000)/")  # 2031-01-01
    ctx = context(lambda _: odata([record_1002(validity_2030(), later)]), name="prices")

    [block] = _read(ctx)

    assert [record["PriceKey"] for record in block.records] == [KEY, "FG-1001|1000|10|PPR0|2031-01-01"]


def test_a_first_read_asks_every_condition_record_of_the_default_type_by_record(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    _read(ctx)

    [call] = ctx.http.calls
    assert call.path == RECORDS
    assert (call.query["$filter"], call.query["$orderby"], call.query["$expand"]) == (
        "ConditionType eq 'PPR0'",
        "ConditionRecord",
        "to_SlsPrcgCndnRecdValidity",
    )


def test_the_prices_read_are_the_condition_type_the_operator_set(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices", condition_type="ZPR1")

    _read(ctx)

    assert ctx.http.calls[0].query["$filter"] == "ConditionType eq 'ZPR1'"


def test_a_read_from_a_position_asks_the_records_changed_then_those_created_since_the_day_before(
    context: MakeContext,
):
    ctx = context(lambda _: odata([]), name="prices")

    _read(ctx, TWO_DAYS_AGO)

    assert [call.query["$filter"] for call in ctx.http.calls] == [CHANGED_LATELY, CREATED_LATELY]


def test_a_look_back_over_midnight_counts_the_day_before(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    _read(ctx, {"at": "2026-12-20T00:05:00+00:00", "of": "PPR0"})

    assert [call.query["$filter"] for call in ctx.http.calls] == [
        "ConditionType eq 'PPR0' and NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange le 2",
        "ConditionType eq 'PPR0' and CreationDate ge datetime'2026-12-18T00:00:00'",
    ]


def test_each_query_of_a_read_from_a_position_pages_by_condition_record(context: MakeContext):
    full = [record_1002(number=f"{each:010d}") for each in range(TOP)]
    after = f" and ConditionRecord gt '{TOP - 1:010d}'"
    ctx = context(_by_filter({CHANGED_LATELY: full, CREATED_LATELY: full}), name="prices")

    _read(ctx, TWO_DAYS_AGO)

    assert [call.query["$filter"] for call in ctx.http.calls] == [
        CHANGED_LATELY,
        CHANGED_LATELY + after,
        CREATED_LATELY,
        CREATED_LATELY + after,
    ]


def test_only_the_last_block_of_a_read_is_where_the_read_began(context: MakeContext):
    full = [record_1002(number=f"{each:010d}") for each in range(TOP)]
    rest_of_changed = CHANGED_LATELY + f" and ConditionRecord gt '{TOP - 1:010d}'"
    pages: dict[str | None, list[dict[str, object]]] = {
        CHANGED_LATELY: full,
        rest_of_changed: [record_1002(number="0000009999")],
        CREATED_LATELY: [record_1002()],
    }
    ctx = context(_by_filter(pages), name="prices")

    found = _read(ctx, TWO_DAYS_AGO)

    assert [(block.cursor, block.last) for block in found] == [
        (TWO_DAYS_AGO, False),
        (TWO_DAYS_AGO, False),
        (ON_NOW, True),
    ]


def test_a_first_reads_blocks_have_no_position_but_the_last(context: MakeContext):
    full = [record_1002(number=f"{each:010d}") for each in range(TOP)]
    rest = f"ConditionType eq 'PPR0' and ConditionRecord gt '{TOP - 1:010d}'"
    ctx = context(
        _by_filter({"ConditionType eq 'PPR0'": full, rest: [record_1002(number="0000009999")]}), name="prices"
    )

    found = _read(ctx)

    assert [(block.cursor, block.last) for block in found] == [(None, False), (ON_NOW, True)]


def test_an_empty_read_is_one_last_block_where_the_read_began(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    assert _read(ctx, TWO_DAYS_AGO) == [Block([], ON_NOW, last=True)]


@pytest.mark.parametrize(
    ("condition_type", "sales_area", "of"), [("ZPR1", None, "ZPR1"), ("PPR0", "1000/10", "PPR0 1000/10")]
)
def test_prices_of_another_kind_than_the_last_reads_are_all_read(
    context: MakeContext, condition_type: str, sales_area: str | None, of: str
):
    ctx = context(lambda _: odata([]), name="prices", condition_type=condition_type)

    [block] = _read(ctx, TWO_DAYS_AGO, **({} if sales_area is None else {"sales_area": sales_area}))

    assert [call.query["$filter"] for call in ctx.http.calls] == [f"ConditionType eq '{condition_type}'"]
    assert block.cursor == {"at": NOW.isoformat(), "of": of}


@pytest.mark.parametrize("related", [None, {"results": [], "__next": "https://s4.example.internal/more"}])
def test_a_condition_record_sap_gave_without_all_its_validities_fails_the_read(context: MakeContext, related: object):
    ctx = context(lambda _: odata([record_1002() | {"to_SlsPrcgCndnRecdValidity": related}]), name="prices")

    with pytest.raises(Fail, match="to_SlsPrcgCndnRecdValidity"):  # else a comparison would delete its prices
        _read(ctx)


def test_a_sales_areas_prices_are_kept_alone_after_the_read(context: MakeContext):
    elsewhere = validity_2030(SalesOrganization="2000")
    ctx = context(lambda _: odata([record_1002(validity_2030(), elsewhere)]), name="prices")

    [block] = _read(ctx, sales_area="2000/10")

    assert [record["PriceKey"] for record in block.records] == ["FG-1001|2000|10|PPR0|2030-01-01"]
    assert ctx.http.calls[0].query["$filter"] == "ConditionType eq 'PPR0'"


@pytest.mark.parametrize(
    "sales_area", ["1000", "1000/10/x", "/10", "1000/"], ids=["one-part", "three", "no-org", "no-channel"]
)
def test_a_sales_area_not_of_an_organisation_and_a_channel_is_refused(sales_area: str):
    with pytest.raises(FlowCodeError, match="a sales area is a sales organisation and a distribution channel"):
        _prices(sales_area=sales_area)


def test_the_prices_are_listed_by_condition_record(context: MakeContext):
    ctx = context(lambda _: odata([record_1002()]), name="prices")

    [block] = list(_prices().list_all(cast(Context, ctx)))

    assert [record["PriceKey"] for record in block.records] == [KEY]
    assert (ctx.http.calls[0].path, ctx.http.calls[0].query["$orderby"]) == (RECORDS, "ConditionRecord")


def test_a_price_is_fetched_by_its_five_part_key(context: MakeContext):
    ctx = context(lambda _: odata([validity_2030(to_SlsPrcgConditionRecord=record_1002())]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [KEY]))

    assert [record["PriceKey"] for record in block.records] == [KEY]
    assert ctx.http.calls[0].path == VALIDITIES
    assert ctx.http.calls[0].query["$filter"] == (
        "Material eq 'FG-1001' and SalesOrganization eq '1000' and DistributionChannel eq '10' "
        "and ConditionType eq 'PPR0' and ConditionValidityStartDate eq datetime'2030-01-01T00:00:00'"
    )


def test_a_fetched_prices_amount_comes_from_its_condition_record(context: MakeContext):
    condition = {"ConditionRateValue": "369.00", "ConditionCurrency": "INR", "ConditionQuantity": "100",
                 "ConditionQuantityUnit": "PC", "ConditionIsDeleted": True}  # fmt: skip
    ctx = context(lambda _: odata([validity_2030(to_SlsPrcgConditionRecord=condition)]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [KEY]))

    found = block.records[0]
    assert (found["ConditionRateValue"], found["ConditionCurrency"]) == (Decimal("369.00"), "INR")
    assert (found["ConditionQuantity"], found["ConditionQuantityUnit"], found["ConditionIsDeleted"]) == (
        Decimal(100),
        "PC",
        True,
    )
    assert ctx.http.calls[0].query["$expand"] == "to_SlsPrcgConditionRecord"


@pytest.mark.parametrize("given", [None, {"__deferred": {"uri": "https://s4.example.internal/more"}}])
def test_a_price_fetched_without_its_condition_record_fails_so_its_amount_is_kept(context: MakeContext, given: object):
    ctx = context(lambda _: odata([validity_2030(to_SlsPrcgConditionRecord=given)]), name="prices")

    with pytest.raises(Fail, match="SAP gave to_SlsPrcgConditionRecord in a shape that is not a record"):
        list(_prices().fetch(cast(Context, ctx), [KEY]))


def test_a_price_sap_no_longer_has_is_deleted(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [KEY]))

    assert (block.records, block.deletes, block.last) == ((), (Deleted(KEY),), True)


def test_a_key_with_a_quote_is_fetched_with_the_quote_doubled(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    list(_prices().fetch(cast(Context, ctx), ["O'B|1000|10|PPR0|2030-01-01"]))

    assert ctx.http.calls[0].query["$filter"].startswith("Material eq 'O''B' and ")


@pytest.mark.parametrize(
    "key",
    [
        "FG-1001|1000|10|PPR0",
        "FG-1001|1000|10|PPR0|2030-01-01|x",
        "FG-1001|1000|10|PPR0|someday",
        "FG-1001|1000|10|ZPR1|2030-01-01",
        "FG-1001|2000|10|PPR0|2030-01-01",
    ],
    ids=["four-parts", "six-parts", "not-a-day", "another-condition-type", "another-sales-area"],
)
def test_a_key_not_of_this_streams_prices_is_deleted_without_a_call(context: MakeContext, key: str):
    ctx = context(lambda _: odata([validity_2030()]), name="prices")

    [block] = list(_prices(sales_area="1000/10").fetch(cast(Context, ctx), [key]))

    assert (block.deletes, ctx.http.calls) == ((Deleted(key),), [])


# -- special prices (design decision 3d) ---------------------------------------------------

FOR_4711 = f"{KEY}|Customer=4711"


def _records(ctx: FakeContext) -> list[dict[str, object]]:
    [block] = _read(ctx)
    return [dict(record) for record in block.records]


def test_a_general_price_is_special_for_nothing(context: MakeContext):
    ctx = context(lambda _: odata([record_1002()]), name="prices")

    [record] = _records(ctx)

    assert (record["PriceKey"], record["SpecialFor"]) == (KEY, {})


def test_a_customers_price_beside_the_general_one_has_a_key_of_its_own(context: MakeContext):
    customers = validity_2030(Customer="4711")
    ctx = context(lambda _: odata([record_1002(validity_2030(), customers)]), name="prices")

    records = _records(ctx)

    assert [(record["PriceKey"], record["SpecialFor"]) for record in records] == [
        (KEY, {}),
        (FOR_4711, {"Customer": "4711"}),
    ]


def test_a_price_lists_blocked_price_is_special_for_both_in_the_names_order(context: MakeContext):
    special = validity_2030(PriceListType="02", ConditionReleaseStatus="A")
    ctx = context(lambda _: odata([record_1002(special)]), name="prices")

    [record] = _records(ctx)

    assert record["SpecialFor"] == {"ConditionReleaseStatus": "A", "PriceListType": "02"}
    assert record["PriceKey"] == f"{KEY}|ConditionReleaseStatus=A|PriceListType=02"


def test_empty_all_zero_descriptive_and_non_text_fields_make_no_price_special(context: MakeContext):
    plain = validity_2030(
        Customer="",
        Supplier="   ",
        SalesDocument="0000000000",
        BPForCustomer="4711",
        ConditionProcessingStatus="X",
        ConditionApplication="V",
        ConditionScaleBasisValue="10",
        ETag="20261222",
        ConditionIsExclusive=True,
        to_SlsPrcgCndnRecdSuplmnt={"results": []},
    )
    ctx = context(lambda _: odata([record_1002(plain)]), name="prices")

    [record] = _records(ctx)

    assert (record["PriceKey"], record["SpecialFor"]) == (KEY, {})


def test_the_division_00_is_a_division_and_makes_a_price_special(context: MakeContext):
    ctx = context(lambda _: odata([record_1002(validity_2030(), validity_2030(Division="00"))]), name="prices")

    assert [record["PriceKey"] for record in _records(ctx)] == [KEY, f"{KEY}|Division=00"]


@pytest.mark.parametrize("name", ["CustomerTaxClassification1", "ProductTaxClassification1"])
def test_a_tax_classification_of_zero_makes_a_price_special(context: MakeContext, name: str):
    ctx = context(lambda _: odata([record_1002(validity_2030(), validity_2030(**{name: "0"}))]), name="prices")

    assert [record["PriceKey"] for record in _records(ctx)] == [KEY, f"{KEY}|{name}=0"]


def test_the_zeros_sap_gives_for_numbers_left_empty_make_no_price_special(context: MakeContext):
    # As SAP's published example answers them: https://help.sap.com, "Read Pricing Condition Records".
    empty = {"SalesDocumentItem": "0", "ConfigurationNumber": "0", "ServiceDocumentItem": "0"}
    ctx = context(lambda _: odata([record_1002(validity_2030(**empty, Customer="10100001"))]), name="prices")

    [record] = _records(ctx)

    assert record["PriceKey"] == f"{KEY}|Customer=10100001"


def test_a_field_not_spelled_as_saps_makes_no_price_special(context: MakeContext):
    ctx = context(lambda _: odata([record_1002(validity_2030(added_field="new"))]), name="prices")

    [record] = _records(ctx)

    assert record["PriceKey"] == KEY


def test_a_price_without_an_amount_is_read_without_one(context: MakeContext):
    ctx = context(lambda _: odata([record_1002() | {"ConditionRateValue": None}]), name="prices")

    [record] = _records(ctx)

    assert record["ConditionRateValue"] is None


def test_a_price_with_no_material_has_an_empty_first_part(context: MakeContext):
    ctx = context(lambda _: odata([record_1002(validity_2030(Material=None))]), name="prices")

    [record] = _records(ctx)

    assert record["PriceKey"] == "|1000|10|PPR0|2030-01-01"


def test_a_price_with_no_material_is_fetched_whether_sap_keeps_it_empty_or_null(context: MakeContext):
    row = validity_2030(Material=None) | {"to_SlsPrcgConditionRecord": record_1002()}
    ctx = context(lambda _: odata([row]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), ["|1000|10|PPR0|2030-01-01"]))

    assert [record["PriceKey"] for record in block.records] == ["|1000|10|PPR0|2030-01-01"]
    assert "Material" not in ctx.http.calls[0].query["$filter"]


def test_a_bar_and_a_percent_in_a_material_are_written_encoded(context: MakeContext):
    ctx = context(lambda _: odata([record_1002(validity_2030(Material="A|B%C"))]), name="prices")

    [record] = _records(ctx)

    assert record["PriceKey"] == "A%7CB%25C|1000|10|PPR0|2030-01-01"


def _two_prices_sap(call: Call) -> WebAnswer:
    """SAP's validities by the five parts: FG-1001's general price and customer 4711's, both from 2030."""
    material = call.query["$filter"].split("'")[1].replace("''", "'")
    rows = [
        validity_2030(Material=material, to_SlsPrcgConditionRecord=record_1002()),
        validity_2030(Material=material, Customer="4711", to_SlsPrcgConditionRecord=record_1002()),
    ]
    return odata(rows)


@pytest.mark.parametrize("key", [KEY, FOR_4711], ids=["the-general-price", "the-customers-price"])
def test_fetching_a_price_gives_that_one_alone(context: MakeContext, key: str):
    ctx = context(_two_prices_sap, name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [key]))

    assert [record["PriceKey"] for record in block.records] == [key]


def test_a_special_price_sap_no_longer_has_is_deleted(context: MakeContext):
    ctx = context(_two_prices_sap, name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [f"{KEY}|Customer=9999"]))

    assert (block.records, block.deletes) == ((), (Deleted(f"{KEY}|Customer=9999"),))


def test_a_fetch_asks_by_the_five_parts_paged_by_condition_record(context: MakeContext):
    ctx = context(_two_prices_sap, name="prices")

    list(_prices().fetch(cast(Context, ctx), [FOR_4711]))

    [call] = ctx.http.calls
    assert call.query["$filter"].endswith("ConditionValidityStartDate eq datetime'2030-01-01T00:00:00'")
    assert (call.query["$orderby"], call.query["$top"]) == ("ConditionRecord", str(TOP))


def test_a_material_with_a_bar_and_a_percent_is_fetched_by_its_key(context: MakeContext):
    key = "A%7CB%25C|1000|10|PPR0|2030-01-01"
    ctx = context(_two_prices_sap, name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [key]))

    assert ctx.http.calls[0].query["$filter"].startswith("Material eq 'A|B%C' and ")
    assert [record["PriceKey"] for record in block.records] == [key]


def test_a_key_with_a_special_part_not_of_a_name_and_a_value_is_deleted_without_a_call(context: MakeContext):
    ctx = context(_two_prices_sap, name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [f"{KEY}|4711"]))

    assert (block.deletes, ctx.http.calls) == ((Deleted(f"{KEY}|4711"),), [])
