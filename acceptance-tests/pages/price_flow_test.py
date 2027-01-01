"""The code of a developer's test of the flow "price-sync": items and their prices given from memory,
sent to a destination whose route may say that clearance items need approval (approvals).

pages/flow_tests.py writes the two texts into the scenario's project and runs them with pytest; what
the test saw is written as that page object reads every flow's test.
"""

# The flow as the developer wrote it: the real connectors' names only.
_FLOWS = '''"""The shop's prices, as a developer writes their flow."""
import fcon_sdk as fc


class ShopDatabase(fc.Source):
    def read(self, ctx, pos, partition=None):
        raise RuntimeError("the test should give its own records")


class Tills(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        raise RuntimeError("the test should give its own tills")


prices = fc.Dataset("prices", source=ShopDatabase(), key="item", change=fc.Full())
flow = fc.Flow("%(flow)s", prices, to=[fc.Route(Tills("%(destination)s"), name="%(destination)s")])
%(precondition)s'''

_CLEARANCE_NEEDS_APPROVAL = '''

@flow.route("%(destination)s").needs_approval
def clearance_items(change):
    return change.op == "upsert" and change.record["clearance"]
'''

_TEST = '''"""The test of the flow, with the kit's memory source and tills."""
import json
from decimal import Decimal

from fcon_sdk.testing import MemoryDestination, MemorySource

from shop_flows.flows import flow


def test_price_sync(fcon_engine):
    source = MemorySource([%(items)s], key="item")
    result = fcon_engine.run(flow, sources={"prices": source},
                             destinations={"%(destination)s": MemoryDestination("%(destination)s")})
    seen = {
        "received": {"%(destination)s": [[each.op, each.key, each.change_id, each.record]
                                         for each in result.received("%(destination)s")]},
        "holds": [[each.key, each.op] for each in result.holds("%(destination)s")],
    }
    with open("%(seen)s", "w", encoding="utf-8") as file:
        json.dump(seen, file, default=str)
'''

_ITEM = '{"item": %d, "price": Decimal("%s"), "clearance": %r}'


class PriceFlow:
    """What the developer's flow and its test say: the items given, where they go, and what needs approval."""

    def __init__(self, flow, destination):
        self.flow = flow
        self.destination = destination
        self.items = []  # each as the test's code writes it
        self.clearance_needs_approval = False

    def give(self, item, price, clearance=False):
        """The test gives the flow the item at that price, on clearance or not."""
        self.items.append(_ITEM % (item, price, clearance))

    def flows_code(self):
        """The flow's module."""
        names = {"flow": self.flow, "destination": self.destination}
        precondition = _CLEARANCE_NEEDS_APPROVAL % names if self.clearance_needs_approval else ""
        return _FLOWS % {**names, "precondition": precondition}

    def test_code(self, seen_file):
        """The test's module, which writes what it saw to that file."""
        return _TEST % {"items": ", ".join(self.items), "destination": self.destination, "seen": seen_file}
