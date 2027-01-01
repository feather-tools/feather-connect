"""A dataset with a poll, a webhook and a nightly full comparison, and a flow that sends it on."""

import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination


class Shop(FetchingMemorySource):
    """The shop's orders: sample records in memory, in place of calls to the shop's API."""

    connection = "shop"  # where an operator sets the webhook's secret

    def list_all(self, ctx):
        """Every order the shop has, for the full comparison."""
        return self.read(ctx, None)


shop = Shop([{"order_id": 1001, "updated_at": 1}], key="order_id", cursor="updated_at")

# --8<-- [start:dataset]
orders = fc.Dataset(
    "orders",
    source=shop,
    key="order_id",
    partition=fc.ByKeyHash(4),
    change=fc.Cursor("updated_at"),  # the poll
    pushes=fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256"),  # the webhook
    compare=fc.Compare(schedule="0 2 * * *"),  # the full comparison, every night at 2
)
# --8<-- [end:dataset]

flow = fc.Flow("orders-sync", orders, to=[MemoryDestination("warehouse")], schedule="* * * * *")
