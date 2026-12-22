"""Values read from Postgres as Feather Connect keeps them, and a read's position as JSON (connector-postgres, design 5)."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from fcon_connector_postgres.values import kept, position_of, resumed_at
from fcon_sdk.changes import Fail

AT_TEN = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "value",
    ["text", 1002, 1.5, Decimal("60.00"), True, date(2026, 12, 20), AT_TEN, {"note": "gift"}, None],
    ids=["text", "integer", "float", "decimal", "boolean", "date", "datetime", "json", "null"],
)
def test_a_value_feather_connect_keeps_passes_as_it_is(value: object):
    assert kept(value) == value


def test_a_uuid_is_read_as_its_text():
    assert kept(uuid.UUID("12345678-1234-5678-1234-567812345678")) == "12345678-1234-5678-1234-567812345678"


def test_bytes_are_read_as_postgress_hex_text():
    assert kept(b"\x01\xff") == "\\x01ff"


def test_a_lists_items_are_kept_one_by_one():
    assert kept([1, uuid.UUID(int=0)]) == [1, "00000000-0000-0000-0000-000000000000"]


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
