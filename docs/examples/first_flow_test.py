"""The tests of the flow orders-sync: `fcon test` runs them."""

from fcon_sdk.testing import MemoryDestination, MemorySource

from shop_flows.orders_sync import flow

ORDERS = [
    {"order_id": 1001, "status": "paid", "total": 250},
    {"order_id": 1002, "status": "open", "total": 90},
]


def test_only_paid_orders_reach_the_warehouse(fcon_engine):
    source, warehouse = MemorySource(ORDERS, key="order_id"), MemoryDestination("warehouse")
    result = fcon_engine.run(flow, sources={"orders": source}, destinations={"warehouse": warehouse})
    assert [change.key for change in result.received("warehouse")] == ["1001"]


def test_an_order_paid_later_is_sent_then(fcon_engine):
    source, warehouse = MemorySource(ORDERS, key="order_id"), MemoryDestination("warehouse")
    fcon_engine.run(flow, sources={"orders": source}, destinations={"warehouse": warehouse})
    source.put({"order_id": 1002, "status": "paid", "total": 90})
    result = fcon_engine.run(flow, sources={"orders": source}, destinations={"warehouse": warehouse})
    assert [change.key for change in result.received("warehouse")] == ["1002"]
