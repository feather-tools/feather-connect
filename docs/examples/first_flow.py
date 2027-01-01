"""The flow orders-sync: a shop's paid orders, sent to a warehouse."""

import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination

SAMPLE = [
    {"order_id": 1001, "status": "paid", "total": 250},
    {"order_id": 1002, "status": "open", "total": 90},
    {"order_id": 1003, "status": "paid", "total": 40},
]

orders = fc.Dataset("orders", source=FetchingMemorySource(SAMPLE, key="order_id"), key="order_id", change=fc.Full())
to_warehouse = fc.Route(MemoryDestination("warehouse"))
flow = fc.Flow("orders-sync", orders, to=[to_warehouse])


@to_warehouse.transform
def paid_only(change, ctx):
    """An order goes to the warehouse once it is paid; a deleted order is deleted there too."""
    if change.record is None or change.record["status"] == "paid":
        return change
    return fc.Skip
