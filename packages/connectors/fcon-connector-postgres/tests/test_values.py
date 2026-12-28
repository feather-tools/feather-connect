"""Values read from Postgres as Feather Connect keeps them (connector-postgres, design 5)."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from fcon_connector_postgres.values import kept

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
