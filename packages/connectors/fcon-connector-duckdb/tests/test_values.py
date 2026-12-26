"""Values as DuckDB is given them, and as Feather Connect keeps the ones it reads (connector-duckdb, design 1, 6)."""

import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from fcon_connector_duckdb.values import kept, text_of

AT_TEN = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
DELHI = timezone(timedelta(hours=5, minutes=30))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, None),
        (True, "true"),
        (False, "false"),
        (Decimal("60.00"), "60.00"),
        (12345678901234567890, "12345678901234567890"),
        (1e16, "10000000000000000"),
        (Decimal("1E+3"), "1000"),
        (1.5e-7, "1.5e-07"),
        ("it's", "it's"),
        (date(2026, 12, 20), "2026-12-20"),
        (datetime(2026, 12, 20, 15, 30, tzinfo=DELHI), "2026-12-20T10:00:00+00:00"),
        (datetime(2026, 12, 20, 10, 0), "2026-12-20 10:00:00"),  # a time without its zone
        ({"total": Decimal("60.00")}, '{"total":60.00}'),
        ([1, "a"], '[1,"a"]'),
    ],
)
def test_a_value_is_given_as_text_duckdb_casts(value: object, text: str | None):
    assert text_of(value) == text


@pytest.mark.parametrize("value", ["text", 1002, 1.5, Decimal("60.00"), True, date(2026, 12, 20), AT_TEN, None])
def test_a_value_feather_connect_keeps_passes_as_it_is(value: object):
    assert kept(value, "VARCHAR") == value


def test_a_json_columns_text_is_read_as_what_it_holds():
    assert kept('{"total": 60.10}', "JSON") == {"total": Decimal("60.10")}
    assert kept('{"total": 60.10}', "VARCHAR") == '{"total": 60.10}'
    assert kept(None, "JSON") is None


def test_a_uuid_is_read_as_its_text():
    assert kept(uuid.UUID(int=0), "UUID") == "00000000-0000-0000-0000-000000000000"


def test_bytes_are_read_as_duckdb_spells_them():
    assert kept(b"\x01\xff", "BLOB") == "\\x01\\xFF"


def test_a_lists_items_are_kept_one_by_one():
    assert kept([1, uuid.UUID(int=0)], "UUID[]") == [1, "00000000-0000-0000-0000-000000000000"]
