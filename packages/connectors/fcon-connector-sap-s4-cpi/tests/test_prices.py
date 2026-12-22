"""The stream "prices": SAP's selling prices of one condition type, by sales area, fetched by their five-part key.

Spec: sap-s4-cpi-connector, "Prices are the selling prices of one condition type", "Each sales
area's prices can be read apart", "A price SAP pushes is read at once" and "Every product and
price can be listed"; design decisions 2, 6 and 9; design.md, Threats (a forged push's key).
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

import pytest

from fcon_connector_sap_s4_cpi import package
from fcon_sdk.changes import Block
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted

from .conftest import FakeContext, MakeContext, odata

PRICES = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity"
KEY = "FG-1001|1000|10|PPR0|2030-01-01"


def price_2030(**changed: object) -> dict[str, object]:
    """FG-1001's PPR0 price from 2030 in 1000/10, as SAP answers it, its condition record expanded."""
    return {
        "__metadata": {"type": "API_SLSPRICINGCONDITIONRECORD_SRV.A_SlsPrcgCndnRecdValidityType"},
        "ConditionRecord": "0000001002",
        "ConditionType": "PPR0",
        "Material": "FG-1001",
        "SalesOrganization": "1000",
        "DistributionChannel": "10",
        "ConditionValidityStartDate": "/Date(1893456000000)/",
        "ConditionValidityEndDate": "/Date(253402214400000)/",
        "ConditionRateValue": "1.00",
        "ConditionCurrency": "XXX",
        "LastChangeDateTime": "/Date(1766221800000+0000)/",
        "to_SlsPrcgConditionRecord": {
            "ConditionRecord": "0000001002",
            "ConditionType": "PPR0",
            "ConditionRateValue": "369.00",
            "ConditionCurrency": "INR",
        },
    } | changed


def _prices(**options: object) -> Source:
    return package.stream("prices", connection="shop-erp", **options)


def _read(ctx: FakeContext, **options: object) -> list[Block]:
    return list(_prices(**options).read(cast(Context, ctx), None))


def test_a_price_is_read_with_its_key_amount_currency_and_days(context: MakeContext):
    ctx = context(lambda _: odata([price_2030()]), name="prices")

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
            "ConditionRecord": "0000001002",
            "LastChangeDateTime": datetime(2025, 12, 20, 9, 10, tzinfo=UTC),
        },
    )


def test_without_its_condition_record_a_prices_amount_is_its_own(context: MakeContext):
    ctx = context(lambda _: odata([price_2030(to_SlsPrcgConditionRecord=None)]), name="prices")

    [block] = _read(ctx)

    assert (block.records[0]["ConditionRateValue"], block.records[0]["ConditionCurrency"]) == (Decimal("1.00"), "XXX")


def test_the_prices_read_are_the_default_condition_types_by_change_time_then_record(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    _read(ctx)

    [call] = ctx.http.calls
    assert call.path == PRICES
    assert (call.query["$filter"], call.query["$orderby"], call.query["$expand"]) == (
        "ConditionType eq 'PPR0'",
        "LastChangeDateTime,ConditionRecord",
        "to_SlsPrcgConditionRecord",
    )


def test_the_prices_read_are_the_condition_type_the_operator_set(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices", condition_type="ZPR1")

    _read(ctx)

    assert ctx.http.calls[0].query["$filter"] == "ConditionType eq 'ZPR1'"


def test_a_sales_areas_prices_are_read_alone(context: MakeContext):
    ctx = context(lambda _: odata([]), name="prices")

    _read(ctx, sales_area="2000/10")

    assert ctx.http.calls[0].query["$filter"] == (
        "ConditionType eq 'PPR0' and SalesOrganization eq '2000' and DistributionChannel eq '10'"
    )


@pytest.mark.parametrize(
    "sales_area", ["1000", "1000/10/x", "/10", "1000/"], ids=["one-part", "three", "no-org", "no-channel"]
)
def test_a_sales_area_not_of_an_organisation_and_a_channel_is_refused(sales_area: str):
    with pytest.raises(FlowCodeError, match="a sales area is a sales organisation and a distribution channel"):
        _prices(sales_area=sales_area)


def test_the_prices_are_listed_by_condition_record(context: MakeContext):
    ctx = context(lambda _: odata([price_2030()]), name="prices")

    [block] = list(_prices().list_all(cast(Context, ctx)))

    assert [record["PriceKey"] for record in block.records] == [KEY]
    assert ctx.http.calls[0].query["$orderby"] == "ConditionRecord"


def test_a_price_is_fetched_by_its_five_part_key(context: MakeContext):
    ctx = context(lambda _: odata([price_2030()]), name="prices")

    [block] = list(_prices().fetch(cast(Context, ctx), [KEY]))

    assert [record["PriceKey"] for record in block.records] == [KEY]
    assert ctx.http.calls[0].query["$filter"] == (
        "Material eq 'FG-1001' and SalesOrganization eq '1000' and DistributionChannel eq '10' "
        "and ConditionType eq 'PPR0' and ConditionValidityStartDate eq datetime'2030-01-01T00:00:00'"
    )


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
    ctx = context(lambda _: odata([price_2030()]), name="prices")

    [block] = list(_prices(sales_area="1000/10").fetch(cast(Context, ctx), [key]))

    assert (block.deletes, ctx.http.calls) == ((Deleted(key),), [])
