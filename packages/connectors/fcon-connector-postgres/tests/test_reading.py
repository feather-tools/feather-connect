"""Reading a table or a query's rows: by a cursor column with its look-back, or whole, in blocks (connector-postgres, design 5).

Spec: postgres-connector, "A table is read by the changes since the last read", "A table without
a change column is read whole", "The rows a query gives are read as a dataset", "A table a side
may not use is named". The shop's orders are keyed by `order_id`, changed at `updated_at`.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from fcon_connector_postgres.reading import QuerySource, TableSource
from fcon_sdk.changes import Block, Fail
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Position

from .conftest import MakeContext, MakeRole, Shop

pytestmark = pytest.mark.database

ORDERS = """
    CREATE TABLE orders (order_id int PRIMARY KEY, total numeric, paid boolean, updated_at timestamptz);
    INSERT INTO orders VALUES
        (1001, 50.00, true, '2026-12-20 09:50+00'),
        (1002, 60.00, false, '2026-12-20 10:00+00');
"""


def _keys(blocks: list[Block]) -> list[object]:
    return [record["order_id"] for block in blocks for record in block.records]


def _read(source: TableSource | QuerySource, shop: Shop, context: MakeContext, pos: Position = None) -> list[Block]:
    return list(source.read(context(shop.settings()), pos))


def test_a_first_cursor_read_reads_every_order_ending_at_the_last_change(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)

    blocks = _read(TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at"), shop, context)

    assert (_keys(blocks), blocks[-1].cursor, blocks[-1].last) == ([1001, 1002], "2026-12-20T10:00:00+00:00", True)


def test_an_order_committed_late_is_read_inside_the_look_back(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    shop.execute("INSERT INTO orders VALUES (1003, 70, true, '2026-12-20 09:55+00');")
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at", overlap=timedelta(minutes=10))

    blocks = _read(source, shop, context, pos="2026-12-20T10:00:00+00:00")

    assert _keys(blocks) == [1001, 1003, 1002]


def test_a_cursor_read_without_a_look_back_starts_at_its_position(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at")

    assert _keys(_read(source, shop, context, pos="2026-12-20T10:00:00+00:00")) == [1002]


def test_an_empty_read_is_one_last_block_keeping_the_position(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at")

    assert _read(source, shop, context, pos="2026-12-21T00:00:00+00:00") == [
        Block(cursor="2026-12-21T00:00:00+00:00", last=True)
    ]


def test_rows_without_a_cursor_value_leave_the_position_at_the_last_one_read(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    shop.execute("INSERT INTO orders VALUES (1003, 70, true, NULL);")
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at")

    assert _read(source, shop, context)[-1].cursor == "2026-12-20T10:00:00+00:00"


def test_a_first_read_gives_the_rows_without_a_cursor_value_before_any_position(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    shop.execute("INSERT INTO orders VALUES (1003, 70, true, NULL);")
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at", block_size=1)

    first = _read(source, shop, context)[0]

    assert (_keys([first]), first.cursor) == (
        [1003],
        None,
    )  # the hub may stop after a block, and go on from its position


def test_a_read_comes_in_blocks_of_the_block_size(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    shop.execute("INSERT INTO orders VALUES (1003, 70, true, '2026-12-20 10:05+00');")
    source = TableSource(table=shop.table("orders"), key="order_id", cursor="updated_at", block_size=2)

    blocks = _read(source, shop, context)

    assert [(_keys([block]), block.cursor, block.last) for block in blocks] == [
        ([1001, 1002], "2026-12-20T10:00:00+00:00", False),
        ([1003], "2026-12-20T10:05:00+00:00", True),
    ]


def test_a_full_read_reads_every_order_by_key_each_time(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    shop.execute("INSERT INTO orders VALUES (1000, 10, true, '2026-12-20 11:00+00');")
    source = TableSource(table=shop.table("orders"), key="order_id")

    reads = [_read(source, shop, context), _read(source, shop, context)]

    assert [(_keys(blocks), blocks[-1].cursor) for blocks in reads] == [([1000, 1001, 1002], None)] * 2


def test_a_row_is_read_with_the_values_feather_connect_keeps(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE orders (order_id uuid, total numeric, at timestamptz, note jsonb, tags text[])")
    shop.execute(
        "INSERT INTO orders VALUES ('12345678-1234-5678-1234-567812345678', 60.00, '2026-12-20 10:00+00', "
        """'{"gift": true}', '{a,b}')"""
    )

    [block] = _read(TableSource(table=shop.table("orders"), key="order_id"), shop, context)

    assert block.records == (
        {
            "order_id": "12345678-1234-5678-1234-567812345678",
            "total": Decimal("60.00"),
            "at": datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
            "note": {"gift": True},
            "tags": ["a", "b"],
        },
    )


def test_a_table_name_is_quoted_as_it_is_written(shop: Shop, context: MakeContext):
    shop.execute('CREATE TABLE "Orders" (order_id int); INSERT INTO "Orders" VALUES (1001);')

    assert _keys(_read(TableSource(table=shop.table("Orders"), key="order_id"), shop, context)) == [1001]


def test_a_query_reads_only_the_rows_it_gives(shop: Shop, context: MakeContext):
    shop.execute(ORDERS)
    source = QuerySource(sql=f"SELECT * FROM {shop.table('orders')} WHERE paid", key="order_id")  # noqa: S608

    assert _keys(_read(source, shop, context)) == [1001]


@pytest.mark.parametrize("cursor", [None, "updated_at"], ids=["whole", "by-its-changes"])
def test_a_query_may_hold_a_percent_sign(shop: Shop, context: MakeContext, cursor: str | None):
    shop.execute(ORDERS)
    query = f"SELECT * FROM {shop.table('orders')} WHERE order_id::text LIKE '%2'"  # noqa: S608
    source = QuerySource(sql=query, key="order_id", cursor=cursor)

    assert _keys(_read(source, shop, context)) == [1002]


def test_a_table_the_read_user_may_not_read_is_named(shop: Shop, context: MakeContext, login_role: MakeRole):
    shop.execute(ORDERS)
    user, password = login_role()
    source = TableSource(table=shop.table("orders"), key="order_id")

    with pytest.raises(Fail) as refused:
        list(source.read(context(shop.settings(user=user, password=password)), None))

    assert refused.value.reason == f"the read side may not read the table {shop.table('orders')}"


def test_a_query_the_read_user_may_not_run_names_the_query(shop: Shop, context: MakeContext, login_role: MakeRole):
    shop.execute(ORDERS)
    user, password = login_role()
    source = QuerySource(sql=f"SELECT * FROM {shop.table('orders')}", key="order_id")  # noqa: S608

    with pytest.raises(Fail, match="the read side may not read the query"):
        list(source.read(context(shop.settings(user=user, password=password)), None))


@pytest.mark.parametrize("block_size", [0, 2.5, True])
def test_a_block_size_that_is_not_a_whole_number_from_1_is_refused(block_size: object):
    with pytest.raises(FlowCodeError, match="block size"):
        TableSource(table="orders", key="order_id", block_size=block_size)  # pyright: ignore[reportArgumentType]
