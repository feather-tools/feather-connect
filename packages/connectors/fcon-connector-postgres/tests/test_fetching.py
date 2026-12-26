"""Fetching rows by their keys, as a table or a query has them now (urgent-work-first, design decision 3).

Spec: postgres-connector, "A row is read again by its key". The shop's orders are keyed by
`order_id`. An error must never read as "not there": the hub would delete the record.
"""

from decimal import Decimal

import pytest

from fcon_connector_postgres.reading import QuerySource, TableSource
from fcon_sdk.changes import Block, Fail, Retry
from fcon_sdk.testing import check_fetch

from .conftest import MakeContext, Shop

pytestmark = pytest.mark.database

ORDERS = """
    CREATE TABLE orders (order_id int PRIMARY KEY, total numeric, paid boolean, updated_at timestamptz, note jsonb);
    INSERT INTO orders VALUES
        (1001, 50.00, true, '2026-12-20 09:50+00', '{"gift": true}'),
        (1002, 60.00, false, '2026-12-20 10:00+00', NULL),
        (1003, 70.00, true, '2026-12-20 10:05+00', NULL);
"""


def _orders(shop: Shop, block_size: int = 500) -> TableSource:
    """The table of orders as a source, made and filled."""
    shop.execute(ORDERS)
    return TableSource(table=shop.table("orders"), key="order_id", block_size=block_size)


def _fetch(source: TableSource | QuerySource, shop: Shop, context: MakeContext, *keys: str) -> list[Block]:
    return list(source.fetch(context(shop.settings()), keys))


def _found(blocks: list[Block]) -> list[str]:
    return sorted(str(record["order_id"]) for block in blocks for record in block.records)


def _gone(blocks: list[Block]) -> list[str]:
    return [each.key for block in blocks for each in block.deletes]


def test_a_table_passes_the_connector_kits_fetch_check(shop: Shop, context: MakeContext):
    check_fetch(_orders(shop), key="order_id", missing="9999", ctx=context(shop.settings()))


def test_a_query_passes_the_connector_kits_fetch_check(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    query = f"SELECT * FROM {shop.table('orders')} WHERE paid AND order_id::text LIKE '1%'"  # noqa: S608
    source = QuerySource(sql=query, key="order_id")

    check_fetch(source, key="order_id", missing="1002", ctx=context(shop.settings()))  # 1002 isn't paid


def test_a_fetched_row_has_its_values_of_now(shop: Shop, context: MakeContext):
    source = _orders(shop)
    shop.execute("UPDATE orders SET total = 65 WHERE order_id = 1002")

    [block] = _fetch(source, shop, context, "1002")

    assert (block.records[0]["total"], block.last) == (Decimal(65), True)


def test_keys_are_asked_for_in_batches_of_the_block_size(shop: Shop, context: MakeContext):
    blocks = _fetch(_orders(shop, block_size=2), shop, context, "1001", "9999", "1003")

    assert [(_found([each]), _gone([each]), each.last) for each in blocks] == [
        (["1001"], ["9999"], False),
        (["1003"], [], True),
    ]


def test_a_key_asked_for_twice_is_answered_once(shop: Shop, context: MakeContext):
    blocks = _fetch(_orders(shop), shop, context, "1001", "1001", "9999", "9999")

    assert (_found(blocks), _gone(blocks)) == (["1001"], ["9999"])


def test_a_fetch_of_no_keys_is_one_empty_last_block(shop: Shop, context: MakeContext):
    assert _fetch(_orders(shop), shop, context) == [Block(last=True)]


@pytest.mark.parametrize("key", ["AB-12", "99999999999999999999", "10\x0001"])
def test_a_key_its_column_cannot_hold_is_not_there_and_the_others_are_found(shop: Shop, context: MakeContext, key: str):
    blocks = _fetch(_orders(shop), shop, context, "1001", key, "1003")

    assert (_found(blocks), _gone(blocks)) == (["1001", "1003"], [key])


def test_a_key_spelled_otherwise_than_its_row_is_never_said_to_be_gone(shop: Shop, context: MakeContext):
    blocks = _fetch(_orders(shop), shop, context, "01001")

    assert (_found(blocks), _gone(blocks)) == (["1001"], [])  # the hub sets the key asked for aside


def test_a_key_is_never_read_as_sql(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE orders (order_id text); INSERT INTO orders VALUES ('1001')")
    source = TableSource(table=shop.table("orders"), key="order_id")
    key = "1001' OR '1'='1"

    blocks = _fetch(source, shop, context, key)

    assert (_found(blocks), _gone(blocks)) == ([], [key])


@pytest.mark.parametrize(
    ("column", "row", "key"),
    [("jsonb", """'"ABC"'""", "ABC"), ("jsonb", """'"1001"'""", "1001"), ("integer[]", "'{1,2}'", "[1, 2]")],
)
def test_a_key_of_a_type_whose_text_is_not_its_value_fails_the_fetch(
    shop: Shop, context: MakeContext, column: str, row: str, key: str
):
    """A key read as "ABC", "1001" or [1, 2] is spelled so, and no such text casts back to it: the row is there all the same."""
    shop.execute(f"CREATE TABLE orders (order_id {column}); INSERT INTO orders VALUES ({row})")  # noqa: S608  # the test's own
    source = TableSource(table=shop.table("orders"), key="order_id")

    with pytest.raises(Fail) as refused:
        _fetch(source, shop, context, key)

    assert f"a key of type {column}" in refused.value.reason


@pytest.mark.parametrize(
    ("made", "column", "key"),
    [
        ("CREATE TYPE size AS ENUM ('small', 'large')", "size", "large"),
        ("CREATE DOMAIN code AS text CHECK (VALUE <> '')", "code", "AB-1"),
    ],
    ids=["enum", "domain over text"],
)
def test_a_key_of_an_enum_or_a_domain_over_an_accepted_type_is_fetched(
    shop: Shop, context: MakeContext, made: str, column: str, key: str
):
    """An enum's label, and a domain's value of an accepted type, cast back to themselves."""
    shop.execute(made)
    shop.execute(f"CREATE TABLE orders (order_id {column}); INSERT INTO orders VALUES ('{key}')")  # noqa: S608  # the test's own
    source = TableSource(table=shop.table("orders"), key="order_id")

    blocks = _fetch(source, shop, context, key, "small" if column == "size" else "ZZ-9")

    assert (_found(blocks), len(_gone(blocks))) == ([key], 1)


def test_a_key_of_a_domain_over_another_type_fails_the_fetch(shop: Shop, context: MakeContext):
    shop.execute("CREATE DOMAIN document AS jsonb; CREATE TABLE orders (order_id document)")
    source = TableSource(table=shop.table("orders"), key="order_id")

    with pytest.raises(Fail) as refused:
        _fetch(source, shop, context, "1001")

    assert "document can't be looked up" in refused.value.reason


def test_a_value_the_querys_own_code_refuses_fails_the_fetch(shop: Shop, context: MakeContext):
    """The error is of the same kind as a key its column can't hold, but the row is there."""
    shop.execute(ORDERS)
    query = f"SELECT order_id, total / (order_id - 1002) AS share FROM {shop.table('orders')}"  # noqa: S608
    source = QuerySource(sql=query, key="order_id")

    with pytest.raises(Fail) as refused:
        _fetch(source, shop, context, "1002")

    assert refused.value.reason == "the query: division by zero"


def test_a_database_out_of_reach_is_tried_again(shop: Shop, context: MakeContext):
    source = _orders(shop)

    with pytest.raises(Retry):
        list(source.fetch(context(shop.settings(port="1")), ["1001"]))
