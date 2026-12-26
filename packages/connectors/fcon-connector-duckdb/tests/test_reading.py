"""Reading a DuckDB table by its changes or whole, and the rows a query gives (connector-duckdb, design decision 3).

Spec: duckdb-connector, "A DuckDB table is read by the changes since the last read, or whole", "The
rows a DuckDB query gives are read as a dataset". The file is free again before the first block.
"""

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from fcon_connector_duckdb.reading import QuerySource, TableSource
from fcon_sdk.changes import Block, Fail
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.testing.connector_kit import check_source_resumes
from fcon_sdk.values import Position

from .conftest import MakeContext, Shop

TEN = "2026-12-20T10:00:00+00:00"


def _with_orders(shop: Shop) -> None:
    shop.execute("CREATE TABLE orders (order_id INTEGER, total DECIMAL(10, 2), updated_at TIMESTAMPTZ)")
    shop.execute("INSERT INTO orders VALUES (1002, 60, '2026-12-20 10:00Z'), (1001, 20, '2026-12-20 09:50Z')")


def _ids(blocks: Iterable[Block]) -> list[object]:
    return [record["order_id"] for block in blocks for record in block.records]


def _by_change(overlap: timedelta | None = None, block_size: int = 500) -> TableSource:
    return TableSource(table="orders", key="order_id", cursor="updated_at", overlap=overlap, block_size=block_size)


def test_a_first_cursor_read_reads_every_order_ending_at_the_last_change(shop: Shop, context: MakeContext):
    _with_orders(shop)

    [read] = _by_change().read(context(shop.settings()), None)

    assert (_ids([read]), read.cursor, read.last) == ([1001, 1002], TEN, True)


def test_an_order_written_late_is_read_inside_the_look_back(shop: Shop, context: MakeContext):
    _with_orders(shop)
    shop.execute("INSERT INTO orders VALUES (1003, 5, '2026-12-20 09:55Z'), (1004, 5, '2026-12-20 09:49Z')")

    read = _by_change(timedelta(minutes=10)).read(context(shop.settings()), TEN)

    assert _ids(read) == [1001, 1003, 1002]


@pytest.mark.parametrize(
    ("column", "values", "position", "read"),
    [
        ("DATE", ("2026-12-19", "2026-12-20"), "2026-12-20", [2]),
        ("TIMESTAMP", ("2026-12-20 09:00", "2026-12-20 10:00"), "2026-12-20T10:00:00", [2]),
        ("BIGINT", ("41", "42"), 42, [2]),
        ("DECIMAL(5, 1)", ("41.5", "42.5"), "42.5", [2]),
        ("VARCHAR", ("a", "b"), "b", [2]),
    ],
)
def test_a_read_resumes_by_a_column_of_any_type(
    shop: Shop, context: MakeContext, column: str, values: tuple[str, str], position: Position, read: list[int]
):
    shop.execute(f"CREATE TABLE orders (order_id INTEGER, updated_at {column})")
    shop.execute("INSERT INTO orders VALUES (1, ?), (2, ?)", list(values))
    ctx = context(shop.settings())

    [whole] = _by_change().read(ctx, None)

    assert (whole.cursor, _ids(_by_change().read(ctx, whole.cursor))) == (position, read)


def test_an_empty_read_is_one_last_block_keeping_the_position(shop: Shop, context: MakeContext):
    _with_orders(shop)
    after = "2026-12-21T00:00:00+00:00"

    assert list(_by_change().read(context(shop.settings()), after)) == [Block([], after, last=True)]


def test_a_first_read_gives_the_rows_without_a_cursor_value_before_any_position(shop: Shop, context: MakeContext):
    _with_orders(shop)
    shop.execute("INSERT INTO orders VALUES (1000, 5, NULL)")

    blocks = list(_by_change(block_size=1).read(context(shop.settings()), None))

    assert [(_ids([block]), block.cursor) for block in blocks] == [
        ([1000], None),
        ([1001], "2026-12-20T09:50:00+00:00"),
        ([1002], TEN),
    ]


def test_a_read_comes_in_blocks_of_the_block_size_only_the_last_one_last(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE orders AS SELECT 5 - i AS order_id FROM range(5) AS t(i)")
    source = TableSource(table="orders", key="order_id", block_size=2)

    blocks = list(source.read(context(shop.settings()), None))

    assert [(_ids([block]), block.last) for block in blocks] == [([1, 2], False), ([3, 4], False), ([5], True)]


def test_a_read_of_many_rows_keeps_their_order(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE orders AS SELECT (i * 7919) % 300000 AS order_id FROM range(300000) AS t(i)")
    source = TableSource(table="orders", key="order_id", block_size=50_000)

    assert _ids(source.read(context(shop.settings()), None)) == list(range(300_000))


def test_the_file_is_free_and_the_rows_are_of_one_moment_while_the_blocks_are_stored(shop: Shop, context: MakeContext):
    _with_orders(shop)
    blocks = TableSource(table="orders", key="order_id", block_size=1).read(context(shop.settings()), None)
    first = next(blocks)

    shop.execute("DELETE FROM orders")  # another program writes the file between two blocks

    assert _ids([first, *blocks]) == [1001, 1002]


def test_a_read_passes_the_connector_kits_resume_check(shop: Shop, context: MakeContext):
    shop.execute(
        "CREATE TABLE orders AS SELECT i AS order_id, TIMESTAMPTZ '2026-12-20 10:00Z' + INTERVAL (i // 3) MINUTE"
        " AS updated_at FROM range(20) AS t(i)"
    )

    check_source_resumes(_by_change(block_size=4), key="order_id", ctx=context(shop.settings()))


def test_a_row_is_read_with_the_values_feather_connect_keeps(shop: Shop, context: MakeContext):
    shop.execute(
        "CREATE TABLE orders AS SELECT 1001 AS order_id, 12.50::DECIMAL(10, 2) AS total, 0.1::DOUBLE AS share,"
        " true AS paid, DATE '2026-12-20' AS day, TIMESTAMPTZ '2026-12-20 10:00Z' AS changed,"
        """ '{"price": 1.10}'::JSON AS note, {'at': TIME '10:00', 'ids': [uuid '00000000-0000-0000-0000-000000000001']}"""
        " AS till, MAP {1: 'one'} AS lines, '\\xAA\\x01'::BLOB AS receipt, INTERVAL 3 DAY AS due, NULL AS gone"
    )

    [read] = TableSource(table="orders", key="order_id").read(context(shop.settings()), None)

    assert read.records == (
        {
            "order_id": 1001,
            "total": Decimal("12.50"),
            "share": 0.1,
            "paid": True,
            "day": date(2026, 12, 20),
            "changed": datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
            "note": {"price": Decimal("1.10")},
            "till": {"at": "10:00:00", "ids": ["00000000-0000-0000-0000-000000000001"]},
            "lines": {"1": "one"},
            "receipt": "\\xAA\\x01",
            "due": "3 days, 0:00:00",
            "gone": None,
        },
    )


@pytest.mark.parametrize("ending", ["", " -- the orders of the north", " LIMIT 10"])
def test_a_query_reads_only_the_rows_it_gives(shop: Shop, context: MakeContext, ending: str):
    _with_orders(shop)
    sql = f"SELECT order_id, sum(total) AS total FROM orders WHERE total > 20 GROUP BY order_id{ending}"  # noqa: S608

    [read] = QuerySource(sql=sql, key="order_id").read(context(shop.settings()), None)

    assert read.records == ({"order_id": 1002, "total": Decimal("60.00")},)


@pytest.mark.parametrize(
    "sql",
    ["SELECT 1 AS order_id, content FROM read_text('/etc/hostname')", "SELECT 1 AS order_id) ; DROP TABLE orders; --"],
)
def test_a_query_reaches_no_other_file_and_changes_nothing(shop: Shop, context: MakeContext, sql: str):
    _with_orders(shop)

    with pytest.raises(Fail, match="^the query: "):
        list(QuerySource(sql=sql, key="order_id").read(context(shop.settings()), None))

    assert len(shop.rows("FROM orders")) == 2


def test_a_missing_table_is_named(shop: Shop, context: MakeContext):
    with pytest.raises(Fail, match="^the table orders: Table with name orders does not exist!$"):
        list(_by_change().read(context(shop.settings()), None))


def test_a_missing_key_or_cursor_column_is_named(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE orders (total INTEGER)")

    with pytest.raises(Fail, match="^there is no column order_id, updated_at in what is read$"):
        list(_by_change().read(context(shop.settings()), None))


@pytest.mark.parametrize("block_size", [0, 2.5, "many"])
def test_a_block_size_that_is_not_a_whole_number_from_1_is_refused(block_size: object):
    with pytest.raises(FlowCodeError, match="is not a whole number from 1 up"):
        TableSource(table="orders", key="order_id", block_size=block_size)  # pyright: ignore[reportArgumentType]
