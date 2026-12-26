"""A block DuckDB doesn't take whole: nothing half-written is left, and the search for refused rows ends (design decision 2)."""

import duckdb
import pytest

from fcon_connector_duckdb import refusals
from fcon_connector_duckdb.refusals import committed
from fcon_connector_duckdb.writing import SliceReplacer, TableWriter
from fcon_sdk.changes import Fail
from fcon_sdk.values import Partition

from .conftest import MakeContext, Shop, block, upsert


def test_a_block_another_write_of_the_table_overtook_is_undone_and_raised(shop: Shop):
    # DuckDB finds the clash only at the commit, which ends the transaction itself.
    shop.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY)")

    with duckdb.connect(str(shop.path)) as connection:

        def write() -> None:
            connection.execute("INSERT INTO orders VALUES (1001)")
            connection.cursor().execute("INSERT INTO orders VALUES (1001)")

        with pytest.raises(duckdb.TransactionException, match="commit"):
            committed(connection, write)

        connection.execute("INSERT INTO orders VALUES (1002)")  # the connection is usable again

    assert shop.rows("SELECT order_id FROM orders ORDER BY order_id") == [{"order_id": 1001}, {"order_id": 1002}]


def test_the_search_for_refused_rows_ends_with_the_block_failed_and_nothing_written(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    shop.create_change_table()
    shop.execute("CREATE TABLE orders (order_id INTEGER, total INTEGER CHECK (total > 0))")
    monkeypatch.setattr(refusals, "TRIED_FOR_S", -1.0)
    sent = block(upsert({"order_id": 1001, "total": 5}), upsert({"order_id": 1002, "total": 0}))

    with pytest.raises(
        Fail, match="^DuckDB refuses so many of the block's rows .* nothing was written: 0 found so far"
    ):
        TableWriter("upsert", table="orders", key="order_id").write(context(shop.settings()), sent)

    assert (shop.rows("FROM orders"), shop.rows("FROM fcon_change")) == ([], [])


def test_a_slice_whose_rows_may_not_be_removed_fails_the_block_blaming_no_row(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY, store VARCHAR)")
    shop.execute("CREATE TABLE lines (order_id INTEGER REFERENCES orders (order_id))")
    shop.execute("INSERT INTO orders VALUES (1001, 'north'); INSERT INTO lines VALUES (1001)")
    sent = block(upsert({"order_id": 1002, "store": "north"}), kind="complete", partition=Partition({"store": "north"}))

    with pytest.raises(
        Fail, match="^the table orders: Violates foreign key constraint because key … is still referenced"
    ):
        SliceReplacer("replace_slice", table="orders", key="order_id").write(context(shop.settings()), sent)

    assert shop.rows("SELECT order_id FROM orders") == [{"order_id": 1001}]


def test_a_refused_row_of_a_slice_leaves_the_slices_other_rows_replaced_and_reversible(
    shop: Shop, context: MakeContext
):
    shop.create_change_table()
    shop.execute("CREATE TABLE orders (order_id INTEGER, store VARCHAR, total INTEGER CHECK (total > 0))")
    shop.execute("INSERT INTO orders VALUES (1001, 'north', 10)")
    ctx, north = context(shop.settings()), Partition({"store": "north"})
    good = upsert({"order_id": 1002, "store": "north", "total": 20})
    sent = block(good, upsert({"order_id": 1003, "store": "north", "total": 0}), kind="complete", partition=north)
    replacer = SliceReplacer("replace_slice", table="orders", key="order_id")

    outcomes = replacer.write(ctx, sent)
    replaced = shop.rows("SELECT order_id FROM orders")
    replacer.reverse(ctx, sent)

    assert (outcomes["1002#0"].status, outcomes["1003#0"].status) == ("applied", "refused")
    assert replaced == [{"order_id": 1002}]
    assert shop.rows("SELECT order_id, total FROM orders") == [{"order_id": 1001, "total": 10}]
