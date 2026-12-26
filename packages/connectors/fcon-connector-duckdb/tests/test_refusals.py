"""A block DuckDB doesn't take whole: nothing half-written is left (connector-duckdb, design decision 2)."""

from collections.abc import Sequence

import duckdb
import pytest

from fcon_connector_duckdb.refusals import written_apart
from fcon_connector_duckdb.table import Prepared

from .conftest import Shop


def test_a_block_another_write_of_the_table_overtook_is_undone_and_raised(shop: Shop):
    # DuckDB finds the clash only at the commit, which ends the transaction itself.
    shop.execute("CREATE TABLE orders (order_id INTEGER PRIMARY KEY)")

    with duckdb.connect(str(shop.path)) as connection:

        def write(_: Sequence[Prepared]) -> None:
            connection.execute("INSERT INTO orders VALUES (1001)")
            connection.cursor().execute("INSERT INTO orders VALUES (1001)")

        with pytest.raises(duckdb.TransactionException, match="commit"):
            written_apart(connection, [], write)

        connection.execute("INSERT INTO orders VALUES (1002)")  # the connection is usable again

    assert shop.rows("SELECT order_id FROM orders ORDER BY order_id") == [{"order_id": 1001}, {"order_id": 1002}]
