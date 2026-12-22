"""Key paging: a read by change time, and a list of everything, page by page without `$skip` (design decision 3).

Spec: sap-s4-cpi-connector, "Only what changed since the last read is read again" and "Every
product and price can be listed". SAP is answered by `$filter`, as the queries ask it.
"""

from collections.abc import Mapping

import pytest

from fcon_connector_sap_s4_cpi.odata import ODataClient
from fcon_connector_sap_s4_cpi.paging import TOP, EntitySet, blocks, by_key, changed_since, last_change, nowhere
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Block

from .conftest import Call, MakeContext, odata

PRODUCTS = EntitySet("sap/opu/odata/sap/API_PRODUCT_SRV/A_Product", "Product", expand="to_Description")
T1 = "/Date(1766221800000+0000)/"  # 2025-12-20T09:10:00Z
T2 = "/Date(1766221860000+0000)/"  # 2025-12-20T09:11:00Z
AT_T1 = "LastChangeDateTime eq datetimeoffset'2025-12-20T09:10:00.000Z'"
AFTER_T1 = "LastChangeDateTime gt datetimeoffset'2025-12-20T09:10:00.000Z'"


def _row(number: int, changed: str = T1) -> dict[str, object]:
    return {"Product": f"P-{number:04d}", "LastChangeDateTime": changed}


def _full(start: int, changed: str = T1) -> list[dict[str, object]]:
    return [_row(start + each, changed) for each in range(TOP)]


def _sap(pages: Mapping[str | None, list[dict[str, object]]]):
    def answer(call: Call) -> WebAnswer:
        return odata(pages[call.query.get("$filter")])

    return answer


def _filters(calls: list[Call]) -> list[str | None]:
    return [call.query.get("$filter") for call in calls]


def test_a_first_read_asks_every_row_by_change_time_then_key(context: MakeContext):
    ctx = context(_sap({None: []}))

    list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, None))

    [call] = ctx.http.calls
    assert call.query == {
        "$top": "200",
        "$orderby": "LastChangeDateTime,Product",
        "$expand": "to_Description",
        "$format": "json",
    }


def test_a_read_from_a_position_asks_from_ten_minutes_before_it(context: MakeContext):
    since = "LastChangeDateTime ge datetimeoffset'2026-12-20T08:50:00.000Z'"
    ctx = context(_sap({since: []}))

    list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, "2026-12-20T09:00:00+00:00"))

    assert _filters(ctx.http.calls) == [since]


def test_after_a_full_page_the_rest_of_its_last_change_time_is_read_then_what_changed_after(context: MakeContext):
    last_key = f"P-{TOP - 1:04d}"
    rest_of_t1 = f"{AT_T1} and Product gt '{last_key}'"
    ctx = context(_sap({None: _full(0), rest_of_t1: [_row(TOP)], AFTER_T1: [_row(TOP + 1, T2)]}))

    pages = list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, None))

    assert [len(page) for page in pages] == [TOP, 1, 1]
    assert _filters(ctx.http.calls) == [None, rest_of_t1, AFTER_T1]


def test_a_change_time_shared_by_more_than_a_page_is_read_by_key_until_drained(context: MakeContext):
    first = f"{AT_T1} and Product gt 'P-{TOP - 1:04d}'"
    second = f"{AT_T1} and Product gt 'P-{2 * TOP - 1:04d}'"
    ctx = context(_sap({None: _full(0), first: _full(TOP), second: [], AFTER_T1: []}))

    pages = list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, None))

    assert [len(page) for page in pages] == [TOP, TOP]
    assert _filters(ctx.http.calls) == [None, first, second, AFTER_T1]


def test_the_streams_own_clauses_come_first(context: MakeContext):
    prices = EntitySet("sap/opu/odata/sap/API_PRODUCT_SRV/A_Product", "Product", filters=("ConditionType eq 'PPR0'",))
    ctx = context(_sap({"ConditionType eq 'PPR0'": []}))

    list(changed_since(ODataClient(ctx, "reading"), prices, None))

    assert _filters(ctx.http.calls) == ["ConditionType eq 'PPR0'"]


def test_a_list_asks_every_row_by_key_then_after_the_last_key(context: MakeContext):
    after = f"Product gt 'P-{TOP - 1:04d}'"
    ctx = context(_sap({None: _full(0), after: []}))

    pages = list(by_key(ODataClient(ctx, "listing"), PRODUCTS))

    assert [len(page) for page in pages] == [TOP]
    assert _filters(ctx.http.calls) == [None, after]
    assert ctx.http.calls[0].query["$orderby"] == "Product"


def test_a_key_with_a_quote_is_asked_with_the_quote_doubled(context: MakeContext):
    rows: list[dict[str, object]] = [{"Product": f"O'B-{each:04d}", "LastChangeDateTime": T1} for each in range(TOP)]
    after = f"Product gt 'O''B-{TOP - 1:04d}'"
    ctx = context(_sap({None: rows, after: []}))

    list(by_key(ODataClient(ctx, "listing"), PRODUCTS))

    assert _filters(ctx.http.calls)[1] == after


def test_each_block_is_at_its_last_rows_change_time():
    pages = iter([[_row(1, T1)], [_row(2, T2)]])

    found = list(blocks(pages, dict, "2025-12-20T09:00:00+00:00", at=last_change))

    assert [(block.cursor, block.last) for block in found] == [
        ("2025-12-20T09:10:00+00:00", False),
        ("2025-12-20T09:11:00+00:00", True),
    ]


def test_an_empty_read_is_one_last_block_where_the_read_was():
    found = list(blocks(iter([]), dict, "2025-12-20T09:00:00+00:00", at=last_change))

    assert found == [Block([], "2025-12-20T09:00:00+00:00", last=True)]


def test_a_listed_block_has_no_position():
    found = list(blocks(iter([[_row(1)]]), dict, None, at=nowhere))

    assert [(block.records, block.cursor, block.last) for block in found] == [((_row(1),), None, True)]


@pytest.mark.parametrize("pages", [[], [[_row(1)]]], ids=["empty", "one-page"])
def test_a_read_ends_with_one_last_block(pages: list[list[dict[str, object]]]):
    found = list(blocks(iter(pages), dict, None, at=last_change))

    assert [block.last for block in found] == [True]
