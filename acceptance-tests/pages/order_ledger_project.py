"""The approvals scenarios' project of orders sent to the route "ledger" as one line per item.

It is the deliveries project (pages/delivery_project.py) with one route, whose transform splits each
order, so one source record makes several changes that wait and are approved together. The ledger is
that project's test destination: it keeps each line as a posting of its own. What waits on the route is
seen and decided with pages/approvals.py.

The transform's code and the names of its fields live here.
"""

from pages import delivery_commands as dc
from pages import delivery_project as dp

ORDER, ITEMS = "order_id", "items"  # an order: its number, and its items as one text, "pen ink"
LINE = "line"  # what the ledger is sent for each item: "1001 pen"

_ONE_LINE_PER_ITEM = '''

@orders_flow.route("%(ledger)s").transform
def one_line_per_item(change, ctx):
    """The ledger gets each order as one line per item."""
    if change.op == "delete":
        return change
    order = change.record["%(order)s"]
    return [replace(change, record={"%(order)s": order, "%(line)s": "%%s %%s" %% (order, item)})
            for item in change.record["%(items)s"].split()]
'''


class OrderLedgerProject(dp.DeliveryProject):
    """The project of the orders and their route "ledger", and the lines the ledger has."""

    def __init__(self, world, catalog, data, server):
        super().__init__(world, catalog)
        self.data = data  # pages/data_commands.py: reads the orders into the dataset
        self.deliveries = dc.DeliveryCommands(world, self, data, server)
        self.routes = [dp.LEDGER]
        self.split = False

    def _module(self, names):
        """The code of the package's module: the orders, their ledger and the transform that splits them."""
        fields = {"ledger": dp.LEDGER, "order": ORDER, "items": ITEMS, "line": LINE}
        return super()._module(names) + _ONE_LINE_PER_ITEM % fields

    def deliver_lines(self, lines):
        """The orders of those lines ("1001 pen") read, then delivered to the ledger."""
        orders = {}
        for line in lines:
            order, item = line.split()
            orders.setdefault(int(order), []).append(item)
        records = [{ORDER: order, ITEMS: " ".join(items)} for order, items in orders.items()]
        self.data.read_unsplit(self.orders_dataset, ORDER, records, setup=True)
        self.deliver()

    def deliver(self):
        """The orders delivered to the ledger; a delivery that waits for approval is no failure."""
        self.deliveries.ended_well(self.deliveries.deliver(dp.LEDGER))

    def lines_held(self):
        """The lines the ledger has, sorted."""
        return sorted(posting.record[LINE] for posting in self.postings(dp.LEDGER))
