"""Key paging: a read by change time, and a list of everything, page by page without `$skip` (design decision 3).

Spec: sap-s4-cpi-connector, "Only what changed since the last read is read again" and "Every
product and price can be listed"; design decision 3c (times finer than the millisecond). SAP is
answered by `$filter`, as the queries ask it.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest

from fcon_connector_sap_s4_cpi.odata import ODataClient
from fcon_connector_sap_s4_cpi.paging import TOP, EntitySet, blocks, by_key, changed_since, last_change, nowhere
from fcon_connector_sap_s4_cpi.values import EPOCH
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Block

from .conftest import Call, MakeContext, odata

PRODUCTS = EntitySet("sap/opu/odata/sap/API_PRODUCT_SRV/A_Product", "Product", expand="to_Description")
T1 = "/Date(1766221800000+0000)/"  # 2025-12-20T09:10:00Z
T2 = "/Date(1766221860000+0000)/"  # 2025-12-20T09:11:00Z
POSITION = "2025-12-20T09:00:00+00:00"
SINCE = "LastChangeDateTime ge datetimeoffset'2025-12-20T08:50:00.000Z'"  # ten minutes before the position
SUB_MILLISECOND = datetime(2025, 12, 20, 9, 10, 0, 500, tzinfo=UTC)  # shown as 09:10:00.000
WITHIN_T1 = (
    "LastChangeDateTime ge datetimeoffset'2025-12-20T09:10:00.000Z' "
    "and LastChangeDateTime lt datetimeoffset'2025-12-20T09:10:00.001Z'"
)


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


class FullPrecisionSap:
    """SAP answering a read of products by `$filter`, `$orderby` and `$top`, comparing change times to the microsecond.

    SAP keeps times finer than the millisecond its JSON shows, so `eq` a shown time can match
    nothing. Raises after `MAX_CALLS` calls, so a read that never ends fails the test.
    """

    MAX_CALLS = 20

    def __init__(self, rows: list[tuple[str, datetime]]) -> None:
        self.rows = rows  # each product's number and its true change time
        self.filters: list[str] = []  # each call's $filter, in order

    def __call__(self, call: Call) -> WebAnswer:
        assert len(self.filters) < self.MAX_CALLS, "the read does not end"
        wanted = call.query.get("$filter", "")
        self.filters.append(wanted)
        found = [row for row in self.rows if all(_holds(clause, row) for clause in wanted.split(" and ") if clause)]
        by_time = call.query["$orderby"].startswith("LastChangeDateTime")
        found.sort(key=lambda row: (row[1], row[0]) if by_time else (row[0],))
        shown: list[dict[str, object]] = [
            {"Product": number, "LastChangeDateTime": f"/Date({(changed - EPOCH) // timedelta(milliseconds=1)}+0000)/"}
            for number, changed in found[: int(call.query["$top"])]
        ]
        return odata(shown)


def _holds(clause: str, row: tuple[str, datetime]) -> bool:
    field, operator, literal = clause.split(" ", 2)
    if field == "Product":
        return _compares(operator, row[0], literal.strip("'"))
    return _compares(operator, row[1], datetime.fromisoformat(literal.removeprefix("datetimeoffset'").rstrip("'")))


def _compares[T: (str, datetime)](operator: str, actual: T, wanted: T) -> bool:
    return {"eq": actual == wanted, "gt": actual > wanted, "ge": actual >= wanted, "lt": actual < wanted}[operator]


def test_a_read_from_a_position_asks_from_ten_minutes_before_it_by_change_time_then_key(context: MakeContext):
    ctx = context(_sap({SINCE: []}))

    list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, POSITION))

    [call] = ctx.http.calls
    assert (call.query["$filter"], call.query["$orderby"]) == (SINCE, "LastChangeDateTime,Product")


def test_rows_sharing_a_time_finer_than_the_millisecond_are_read_whole_and_the_read_ends(context: MakeContext):
    sap = FullPrecisionSap([(f"P-{each:04d}", SUB_MILLISECOND) for each in range(TOP + 50)])
    ctx = context(sap)

    pages = list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, POSITION))

    assert {row["Product"] for page in pages for row in page} == {f"P-{each:04d}" for each in range(TOP + 50)}
    assert sap.filters == [
        SINCE,
        WITHIN_T1,
        f"{WITHIN_T1} and Product gt 'P-{TOP - 1:04d}'",
        "LastChangeDateTime ge datetimeoffset'2025-12-20T09:10:00.001Z'",
    ]


def test_the_rows_within_a_full_pages_last_millisecond_are_read_by_key_from_the_start(context: MakeContext):
    sap = FullPrecisionSap([(f"P-{each:04d}", SUB_MILLISECOND) for each in range(TOP)])
    ctx = context(sap)

    list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, POSITION))

    assert [call.query["$orderby"] for call in ctx.http.calls] == [
        "LastChangeDateTime,Product",
        "Product",
        "Product",
        "LastChangeDateTime,Product",
    ]


def test_after_a_full_page_the_read_goes_on_from_the_next_millisecond(context: MakeContext):
    later = SUB_MILLISECOND + timedelta(minutes=1)
    sap = FullPrecisionSap([*((f"P-{each:04d}", SUB_MILLISECOND) for each in range(TOP)), ("P-9999", later)])
    ctx = context(sap)

    pages = list(changed_since(ODataClient(ctx, "reading"), PRODUCTS, POSITION))

    assert [row["Product"] for row in pages[-1]] == ["P-9999"]


def test_the_streams_own_clauses_come_first(context: MakeContext):
    prices = EntitySet("sap/opu/odata/sap/API_PRODUCT_SRV/A_Product", "Product", filters=("ConditionType eq 'PPR0'",))
    ctx = context(_sap({f"ConditionType eq 'PPR0' and {SINCE}": []}))

    list(changed_since(ODataClient(ctx, "reading"), prices, POSITION))

    assert _filters(ctx.http.calls) == [f"ConditionType eq 'PPR0' and {SINCE}"]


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
