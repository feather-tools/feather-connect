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
from fcon_sdk.changes import Block
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Position

from .conftest import NOW, Call, FakeContext, MakeContext, odata

SERVICE = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV"
RECORDS = f"{SERVICE}/A_SlsPrcgConditionRecord"
VALIDITIES = f"{SERVICE}/A_SlsPrcgCndnRecdValidity"
KEY = "FG-1001|1000|10|PPR0|2030-01-01"
ON_NOW = NOW.isoformat()  # where a read that began at the tests' clock leaves its blocks
TWO_DAYS_AGO = "2026-12-18T09:00:00+00:00"  # a position: ten minutes before it is still 18 December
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

    _read(ctx, "2026-12-20T00:05:00+00:00")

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
    ctx = context(lambda _: odata([validity_2030(ConditionRateValue="1.00")]), name="prices")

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


def test_without_its_condition_record_a_fetched_prices_amount_is_its_own(context: MakeContext):
    fetched = validity_2030(ConditionRateValue="1.00", ConditionCurrency="XXX")
    ctx = context(lambda _: odata([fetched]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [KEY]))

    assert (block.records[0]["ConditionRateValue"], block.records[0]["ConditionCurrency"]) == (Decimal("1.00"), "XXX")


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
