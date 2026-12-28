"""What connectors to a database of tables share (connector-duckdb, design decision 7): options, values, positions, slices."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from fcon_sdk.change_detection import Cursor, Full
from fcon_sdk.changes import ChangeBlock, Fail
from fcon_sdk.core.keys import block_key
from fcon_sdk.kit import General
from fcon_sdk.kit.tables import (
    kept,
    position_of,
    read_general,
    removed_ref,
    resumed_at,
    slice_columns,
    write_general,
)
from fcon_sdk.values import Partition

AT_TEN = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def test_a_stream_with_a_cursor_column_is_read_by_it_less_the_look_back():
    given = {"table": "orders", "key": "order_id", "cursor": "updated_at", "overlap": timedelta(minutes=10)}

    assert read_general(given) == General("order_id", Cursor("updated_at", timedelta(minutes=10)))


def test_a_stream_without_a_cursor_column_is_read_whole_with_the_flows_delete_cap_or_a_fifth():
    assert read_general({"key": "order_id", "delete_cap": 0.5}) == General("order_id", Full(0.5))
    assert read_general({"key": "order_id"}) == General("order_id", Full(0.2))


def test_an_operation_takes_its_key_from_the_flow():
    assert write_general({"table": "orders", "key": "order_id"}) == General("order_id")


def test_a_value_feather_connect_has_a_type_for_is_kept_as_it_is():
    value = {"total": Decimal("60.00"), "at": AT_TEN, "day": date(2026, 12, 20), "tags": ["a", None, True, 1.5]}

    assert kept(value, str) == value


def test_a_value_of_another_type_is_spelled_wherever_it_is():
    order = uuid.UUID(int=0)

    assert kept({"id": order, "all": [order], 7: order}, lambda _: "spelled") == {
        "id": "spelled",
        "all": ["spelled"],
        "7": "spelled",
    }


def test_a_slice_without_a_time_range_names_a_column_with_every_value():
    assert slice_columns(Partition({"store": "north", "day": "Monday"})) == {"store": "north", "day": "Monday"}


def test_a_slice_with_a_time_range_names_no_column_with_its_day_or_month():
    of_a_day = Partition({"store": "north", "day": "2026-12-20"}, AT_TEN, AT_TEN + timedelta(days=1))

    assert slice_columns(of_a_day) == {"store": "north"}


def test_a_removed_row_is_named_by_the_deliverys_first_block_and_its_key():
    third = ChangeBlock("delivery-1", 2, Partition({}), "complete", block_key("delivery-1", 2), ())

    assert removed_ref(third, "1002") == f"{block_key('delivery-1', 0)}:removed:1002"


@pytest.mark.parametrize(
    ("value", "position"),
    [
        (AT_TEN, "2026-12-20T10:00:00+00:00"),
        (date(2026, 12, 20), "2026-12-20"),
        (Decimal("17.5"), "17.5"),
        (42, 42),
        ("b-17", "b-17"),
    ],
    ids=["datetime", "date", "decimal", "integer", "text"],
)
def test_a_cursor_value_becomes_a_json_position(value: object, position: object):
    assert position_of(value) == position


def test_a_read_resumes_a_look_back_before_a_time_position():
    assert resumed_at("2026-12-20T10:00:00+00:00", timedelta(minutes=10)) == AT_TEN - timedelta(minutes=10)


def test_a_look_back_from_a_day_resumes_at_the_whole_day_it_reaches():
    resumed = resumed_at("2026-12-20", timedelta(minutes=10))

    assert (type(resumed), resumed) == (date, date(2026, 12, 19))  # a time would leave out the rows of the 19th


@pytest.mark.parametrize("overlap", [None, timedelta(0)], ids=["no-look-back", "a-look-back-of-zero"])
def test_a_read_without_a_look_back_resumes_at_its_position(overlap: timedelta | None):
    assert resumed_at("2026-12-20T10:00:00+00:00", overlap) == "2026-12-20T10:00:00+00:00"


def test_a_position_that_is_not_a_time_resumes_as_it_is():
    assert resumed_at(42, timedelta(minutes=10)) == 42


def test_a_look_back_from_a_text_position_fails_saying_it_needs_a_time_cursor():
    with pytest.raises(Fail) as failed:
        resumed_at("b-17", timedelta(minutes=10))

    assert failed.value.reason == (
        "the look-back (overlap=) needs a cursor column of dates or times: the read's position is not one"
    )
