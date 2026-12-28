"""Reading a DuckDB row again by its key, for an event that only names it (urgent-work-first, 3).

A key with no row is a delete; an error never is.
"""

from collections.abc import Sequence
from decimal import Decimal

import pytest

from fcon_connector_duckdb.reading import QuerySource, TableSource
from fcon_sdk.changes import Block, Fail
from fcon_sdk.testing.connector_kit import check_fetch

from .conftest import MakeContext, Shop

SOURCE = TableSource(table="orders", key="order_id", block_size=2)


def _with_orders(shop: Shop, key: str = "INTEGER") -> None:
    shop.execute(f"CREATE TABLE orders (order_id {key}, total DECIMAL(10, 2), day DATE)")


def _of(blocks: Sequence[Block]) -> tuple[list[object], list[str]]:
    """The keys of the records found and of those said to be gone."""
    found = [record["order_id"] for block in blocks for record in block.records]
    return found, [gone.key for block in blocks for gone in block.deletes]


@pytest.mark.parametrize("source", [SOURCE, QuerySource(sql="SELECT * FROM orders", key="order_id")])
def test_both_streams_pass_the_connector_kits_fetch_check(
    shop: Shop, context: MakeContext, source: TableSource | QuerySource
):
    _with_orders(shop)
    shop.execute("INSERT INTO orders VALUES (1001, 20.10, '2026-12-20'), (1002, 60, NULL), (1003, NULL, NULL)")

    check_fetch(source, key="order_id", missing="1009", ctx=context(shop.settings()))


def test_keys_are_asked_for_once_each_in_blocks_of_the_block_size(shop: Shop, context: MakeContext):
    _with_orders(shop)
    shop.execute("INSERT INTO orders (order_id) VALUES (1001), (1002), (1003)")

    blocks = list(SOURCE.fetch(context(shop.settings()), ["1001", "1009", "1001", "1003"]))

    assert [(_of([block]), block.last) for block in blocks] == [(([1001], ["1009"]), False), (([1003], []), True)]


def test_a_fetch_of_no_keys_is_one_empty_last_block(shop: Shop, context: MakeContext):
    _with_orders(shop)

    assert list(SOURCE.fetch(context(shop.settings()), [])) == [Block(last=True)]


def test_a_key_its_column_cannot_hold_is_not_there_and_never_read_as_sql(shop: Shop, context: MakeContext):
    _with_orders(shop)
    shop.execute("INSERT INTO orders (order_id) VALUES (1001)")
    odd = "1001'); DROP TABLE orders; --"

    assert _of(list(SOURCE.fetch(context(shop.settings()), [odd, "1001"]))) == ([1001], [odd])


def test_a_key_spelled_otherwise_than_its_row_is_never_said_to_be_gone(shop: Shop, context: MakeContext):
    _with_orders(shop)
    shop.execute("INSERT INTO orders (order_id) VALUES (1001)")

    assert _of(list(SOURCE.fetch(context(shop.settings()), ["01001"]))) == ([1001], [])


@pytest.mark.parametrize(
    ("column", "value", "key"),
    [
        ("VARCHAR", "N-1", "N-1"),
        ("DECIMAL(6, 1)", "10.5", "10.5"),
        ("UUID", "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000001"),
        ("DATE", "2026-12-20", "2026-12-20"),
        ("TIMESTAMPTZ", "2026-12-20 10:00:00+00", "2026-12-20 10:00:00+00:00"),
        ("ENUM ('north', 'south')", "north", "north"),
        ("BOOLEAN", "true", "True"),
    ],
)
def test_a_key_of_a_type_whose_text_is_its_value_is_found(
    shop: Shop, context: MakeContext, column: str, value: str, key: str
):
    _with_orders(shop, column)
    shop.execute("INSERT INTO orders VALUES (?, 1, NULL)", [value])

    [block] = SOURCE.fetch(context(shop.settings()), [key])

    assert ([record["total"] for record in block.records], block.deletes) == ([Decimal("1.00")], ())


@pytest.mark.parametrize("column", ["JSON", "INTEGER[]", "TIMESTAMP_NS", "STRUCT(a INTEGER)", "BLOB"])
def test_a_key_of_a_type_whose_text_is_not_its_value_fails_the_fetch(shop: Shop, context: MakeContext, column: str):
    _with_orders(shop, column)

    with pytest.raises(Fail, match="can't be looked up by the text a record's key is kept as"):
        list(SOURCE.fetch(context(shop.settings()), ["1001"]))


def test_a_value_the_querys_own_code_refuses_fails_the_fetch(shop: Shop, context: MakeContext):
    source = QuerySource(sql="SELECT 1001 AS order_id, CAST('a-secret' AS INTEGER) AS total", key="order_id")

    with pytest.raises(Fail, match="^the query: Could not convert string … to INT32$"):
        list(source.fetch(context(shop.settings()), ["1001"]))


def test_a_query_without_the_key_column_fails_the_fetch(shop: Shop, context: MakeContext):
    with pytest.raises(Fail, match="^there is no column order_id to find a record by$"):
        list(QuerySource(sql="SELECT 1 AS id", key="order_id").fetch(context(shop.settings()), ["1001"]))
