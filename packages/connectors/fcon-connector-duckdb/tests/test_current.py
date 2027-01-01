"""What a DuckDB table has now for a block's changes, for the approval gate (approval-gate, decision 6)."""

from decimal import Decimal

import pytest

from fcon_connector_duckdb.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Change
from fcon_sdk.connectors import Deletes, implements
from fcon_sdk.testing.connector_kit import check_current

from .conftest import MakeContext, Shop, block, delete, upsert

ORDER_COPY = "CREATE TABLE order_copy (order_id INTEGER, total DECIMAL(10, 2), note JSON, deleted_at TIMESTAMPTZ)"


@pytest.mark.parametrize("deletes", ["apply", "soft", "skip"])
def test_the_connector_kits_check_passes(shop: Shop, context: MakeContext, deletes: Deletes):
    shop.create_change_table()
    shop.execute(ORDER_COPY)
    writer = TableWriter("upsert", table="order_copy", key="order_id", deletes=deletes)
    orders = [{"order_id": 1001, "total": Decimal("12.50")}, {"order_id": 1002, "total": 60, "note": {"gift": True}}]

    check_current(writer, orders, lambda: shop.rows("FROM order_copy"), key="order_id", ctx=context(shop.settings()))


def test_only_the_fields_a_change_carries_are_given_and_its_key_when_it_carries_none(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    shop.execute("INSERT INTO order_copy (order_id, total) VALUES (1001, 20), (1002, 50)")
    writer = TableWriter("upsert", table="order_copy", key="order_id")

    now = writer.current(
        context(shop.settings()),
        [upsert({"order_id": 1001, "total": 30, "colour": "red"}), delete("1002"), delete("x")],
    )

    assert now == {"1001#0": {"order_id": 1001, "total": Decimal("20.00")}, "1002#0": {"order_id": 1002}, "x#0": None}


def test_a_marked_row_is_there_when_the_flow_does_not_mark_deletes(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    shop.execute("INSERT INTO order_copy (order_id, deleted_at) VALUES (1001, now())")
    asked = [upsert({"order_id": 1001})]

    def now(deletes: Deletes) -> object:
        writer = TableWriter("upsert", table="order_copy", key="order_id", deletes=deletes)
        return writer.current(context(shop.settings()), asked)["1001#0"]

    assert (now("soft"), now("apply")) == (None, {"order_id": 1001})


def test_a_record_without_its_key_field_is_asked_for_by_the_hubs_key(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    shop.execute("INSERT INTO order_copy (order_id, total) VALUES (1001, 20)")
    change = Change("1001#0", "upsert", "1001", {"total": 30}, "a-key")

    now = TableWriter("upsert", table="order_copy", key="order_id").current(context(shop.settings()), [change])

    assert now == {"1001#0": {"total": Decimal("20.00")}}


def test_a_table_replaced_by_the_slice_gives_every_column_of_a_row(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    shop.execute("INSERT INTO order_copy (order_id, total, note) VALUES (1001, 20, '\"by hand\"')")
    replacer = SliceReplacer("replace_slice", table="order_copy", key="order_id")

    now = replacer.current(context(shop.settings()), [upsert({"order_id": 1001, "total": 30})])

    # Every column: a replacement clears the ones it doesn't send, so an approval is checked against them too.
    assert now == {"1001#0": {"order_id": 1001, "total": Decimal("20.00"), "note": "by hand", "deleted_at": None}}


def test_a_table_replaced_by_the_slice_is_read_too_and_one_appended_to_is_not(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    replacer = SliceReplacer("replace_slice", table="order_copy", key="order_id")

    assert replacer.current(context(shop.settings()), block(delete("1001")).changes) == {"1001#0": None}
    assert not implements(Appender("append", table="order_log", key="order_id"), "current")
