"""The tests of the table to warehouse flow, with simulated rows and the flow library's test kit: `fcon test` runs them.

The rows are shaped as the sample table `orders` holds them (sql/sample.sql); the warehouse is a
memory destination, keeping each key's latest row as the DuckDB package's `upsert` does.
"""

from datetime import UTC, datetime
from decimal import Decimal

from table_to_warehouse.flows import ORDERS_TO_DUCKDB, orders_to_warehouse

from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource


def order(order_id: int = 1001, total: str = "369.00", *, updated: int = 1) -> dict[str, object]:
    """A row of the table `orders`: order 1001 of 369.00 unless told otherwise, changed on the `updated` day of December."""
    return {
        "order_id": order_id,
        "customer": "C-001",
        "total": Decimal(total),
        "updated_at": datetime(2026, 12, updated, 10, 0, tzinfo=UTC),
    }


def test_an_order_reaches_the_warehouse_as_it_is_in_the_table(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([order()], key="order_id", cursor="updated_at")
    result = fcon_engine.run(
        orders_to_warehouse,
        sources={"orders": source},
        destinations={ORDERS_TO_DUCKDB: MemoryDestination(ORDERS_TO_DUCKDB)},
    )
    assert [change.record for change in result.received(ORDERS_TO_DUCKDB)] == [order()]


def test_only_a_changed_order_is_sent_again(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([order(), order(1002, "129.00")], key="order_id", cursor="updated_at")
    warehouse = {ORDERS_TO_DUCKDB: MemoryDestination(ORDERS_TO_DUCKDB)}
    fcon_engine.run(orders_to_warehouse, sources={"orders": source}, destinations=warehouse)
    source.put(order(total="405.00", updated=2))
    again = fcon_engine.run(orders_to_warehouse, sources={"orders": source}, destinations=warehouse)
    assert [change.record for change in again.received(ORDERS_TO_DUCKDB)] == [order(total="405.00", updated=2)]


def test_the_flow_runs_every_15_minutes_unless_an_operator_says_otherwise() -> None:
    assert orders_to_warehouse.schedule == "every 15m"
