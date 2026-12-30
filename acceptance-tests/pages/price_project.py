"""The approvals scenarios' project: the prices of a chain of stores, split by store, sent to the
stores' tills by the route "tills", and the tills themselves.

It extends the deliveries project (pages/delivery_project.py): the same folder of the scenario's own,
built with `fcon build` and recorded the same way, with this module's code instead of the orders'. As
the scenario says, the route replaces a store's prices as a whole, leaves out the items not for sale, or
turns each price into euros at the day's rate, and the hub can read the tills' own values or not.

The tills are a test destination (`fc.Destination`) that keeps every store's items in one JSON file,
`tills.json`, by store and item, and adds a line to `received.jsonl` for each change it is sent, in
order. A scenario changes an item at the tills by hand by writing that file.

The source is this page object: it holds the prices each store has now, and `deliver` reads every
store changed since the last time in full (`fcon data read --complete`), so an item no longer there is
a delete, then has a worker deliver them.

The file names, the module's code and the names of the dataset, its fields and its route live here.
"""

import json
from dataclasses import dataclass, replace
from decimal import Decimal

from pages import delivery_commands as dc
from pages import delivery_project as dp

PRICES = "prices"
PRICES_FLOW = "prices-out"
TILLS = "tills"
ITEM, STORE, PRICE, DEPARTMENT = "item", "store", "price", "department"
NAME = "name"
OTHER_PRICE = "50.00"  # the price of an item the scenario names no price for
HELD_FILE = "tills.json"  # {"12": {"1001": {"item": 1001, "price": "100.00", ...}}}
RATE_FILE = "day-rate.txt"  # the euros one unit of the source's prices is worth today, read by the route's transform
RECEIVED_FILE = "received.jsonl"  # one line per change sent: {"op": "upsert", "item": "1001", "price": "110.00"}

_MODULE = '''"""The prices of a chain of stores, sent to the stores' tills: version %(version)s."""

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

FOLDER = Path(%(folder)r)


class Tills(fc.Destination):
    """The tills: every store's items with their prices, in one JSON file, by store and item.

    With replaces_store, the first block of a new delivery empties the store before it is written.
    """

    repeat_safe = "update_by_key"

    def __init__(self, name, replaces_store=False):
        super().__init__(name)
        self.replaces_store = replaces_store
        self._replaced_by = None

    def _held(self):
        """What the tills hold: store -> item -> its record."""
        path = FOLDER / "%(held_file)s"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def write(self, ctx, block):
        """Takes the block's prices and removes its deleted items, noting each change sent."""
        held = self._held()
        store = held.setdefault(str(block.partition.values["%(store)s"]), {})
        if self.replaces_store and self._replaced_by != block.delivery_id:
            store.clear()
            self._replaced_by = block.delivery_id
        with (FOLDER / "%(received_file)s").open("a", encoding="utf-8") as received:
            for change in block.changes:
                price = None if change.op == "delete" else str(change.record["%(price)s"])
                received.write(json.dumps({"op": change.op, "item": change.key, "price": price}) + "\\n")
                if change.op == "delete":
                    store.pop(change.key, None)
                else:
                    store[change.key] = dict(change.record)
        (FOLDER / "%(held_file)s").write_text(json.dumps(held, default=str), encoding="utf-8")
        return fc.Outcomes.all_applied(block)


class ReadableTills(Tills):
    """Tills whose values the hub can read."""

    def current(self, ctx, changes):
        """The record the tills have for each change's item, by change id; None for an item they lack."""
        items = {item: record for store in self._held().values() for item, record in store.items()}
        return {change.change_id: self._as_sent(items.get(change.key)) for change in changes}

    def _as_sent(self, record):
        """The record with its price a decimal again, as the hub sent it."""
        return None if record is None else {**record, "%(price)s": Decimal(record["%(price)s"])}


prices = fc.Dataset("%(prices)s", source=MemorySource(key="%(item)s"), key="%(item)s",
                    partition=[fc.ByValue("%(store)s")], change=fc.Full(), allow_empty=True)
prices_flow = fc.Flow(
    "%(prices_flow)s",
    prices,
    to=[fc.Route(%(tills_class)s("%(tills)s", replaces_store=%(replaces)r), name="%(tills)s",
                 write_mode="%(write_mode)s"%(approval)s%(review)s)],
)
'''

_ONLY_FOR_SALE = '''

@prices_flow.route("%(tills)s").transform
def only_items_for_sale(change, ctx):
    """The tills get the items for sale only."""
    if change.op == "upsert" and not change.record["for_sale"]:
        return fc.Skip
    return change
'''


_IN_EUROS = '''

@prices_flow.route("%(tills)s").transform
def price_in_euros(change, ctx):
    """The tills get each price in euros, at the rate the folder's %(rate_file)s holds when the transform runs."""
    if change.op == "delete":
        return change
    rate = Decimal((FOLDER / "%(rate_file)s").read_text(encoding="utf-8"))
    euros = (change.record["%(price)s"] * rate).quantize(Decimal("0.01"))
    return replace(change, record={**change.record, "%(price)s": euros})
'''


_CLEARANCE_NEEDS_APPROVAL = '''

@prices_flow.route("%(tills)s").needs_approval
def clearance_items(change):
    """A person approves every change of a clearance item."""
    return change.op == "upsert" and change.record["clearance"]
'''


@dataclass(frozen=True)
class ItemPrice:
    """One item of one store as the source has it: its price, as text with two decimals, and what describes it."""

    item: int
    store: int
    price: str = OTHER_PRICE
    unit: str = "pc"
    department: str = "dairy"
    for_sale: bool = True
    clearance: bool = False
    name: str | None = None  # what the item is called; an item without one is known by its number

    def json_line(self):
        """The item as one JSON object, its price a number with two decimals (json.dumps would print 100.0)."""
        others = {"item": self.item, "store": self.store, "unit": self.unit, DEPARTMENT: self.department,
                  "for_sale": self.for_sale, "clearance": self.clearance}  # fmt: skip
        others |= {} if self.name is None else {NAME: self.name}
        return '%s, "price": %s}' % (json.dumps(others)[:-1], self.price)


class PriceProject(dp.DeliveryProject):
    """The project of the prices and their route "tills", the source the prices come from, and the tills."""

    def __init__(self, world, catalog, data, server):
        super().__init__(world, catalog)
        self.data = data  # pages/data_commands.py: reads the prices into the dataset
        self.deliveries = dc.DeliveryCommands(world, self, data, server)
        self.routes = [TILLS]
        self.replaces_store = False
        self.only_for_sale = False  # the route leaves out the items not for sale
        self.in_euros = False  # the route turns each price into euros at the day's rate
        self.readable = False  # the hub can read the tills' values
        self.flow_rules = {}  # the rules the flow itself gives its route: name -> its line
        self.rules_required = False  # the flow marks them required
        self.clearance_needs_approval = False  # the flow's own code says clearance items need approval
        self.titled_by_name = False  # the flow says a change of its route is titled by the item's name
        self.stores = {}  # store -> item -> ItemPrice, as the source has them now
        self._changed_stores = set()  # the stores changed at the source since the last read
        self.removed = []  # the items the scenario took away last
        self._received_before = 0  # how many changes the tills had been sent when note_received was called

    # -- the code ------------------------------------------------------------------

    @property
    def prices_dataset(self):
        """The dataset's full name in the catalog."""
        return self.full_name(PRICES)

    def _names(self):
        """The names the module's code is written with."""
        return {
            "package": dp.PACKAGE, "version": self.version_text(), "folder": str(self.warehouse), "prices": PRICES,
            "prices_flow": PRICES_FLOW, "tills": TILLS, "item": ITEM, "store": STORE, "price": PRICE,
            "held_file": HELD_FILE, "received_file": RECEIVED_FILE, "rate_file": RATE_FILE,
            "replaces": self.replaces_store,
            "write_mode": "replace_slice" if self.replaces_store else "upsert",
            "tills_class": "ReadableTills" if self.readable else "Tills",
            "approval": self._approval_code(),
            "review": ", review=fc.Review(title=%r)" % NAME if self.titled_by_name else "",
        }  # fmt: skip

    def _approval_code(self):
        """The route's `approval=`, holding the flow's own rules; nothing when it has none."""
        if not self.flow_rules:
            return ""
        lines = ", ".join("%r: fc.Rule(%r, required=%r)" % (name, line, self.rules_required)
                          for name, line in self.flow_rules.items())  # fmt: skip
        return ", approval=fc.Approval(rules={%s})" % lines

    def _module(self, names):
        """The code of the package's module: the tills, the prices and their route."""
        module = _MODULE % names
        module += _ONLY_FOR_SALE % names if self.only_for_sale else ""
        module += _CLEARANCE_NEEDS_APPROVAL % names if self.clearance_needs_approval else ""
        return module + (_IN_EUROS % names if self.in_euros else "")

    def give_prices(self, replaces_store=False, only_for_sale=False, in_euros=False, readable=False):
        """As setup: the project, its prices going to the tills, recorded in the scenario's catalog."""
        self.replaces_store = replaces_store
        self.only_for_sale = only_for_sale
        self.in_euros = in_euros
        self.readable = readable
        self._record()
        self.world.screen.note("%s %s recorded: the prices go to the tills" % (dp.PACKAGE, self.version_text()))

    def give_prices_with_rule(self, rule, required=False):
        """As setup: the project, its flow giving its route that rule (a name and its line), required or not; recorded."""
        self.flow_rules = dict([rule])
        self.rules_required = required
        self.give_prices()

    def give_prices_with_precondition(self):
        """As setup: the project, its flow's own code saying clearance items need approval; recorded."""
        self.clearance_needs_approval = True
        self.give_prices()

    def install_with_rule(self, rule):
        """A new version of the package, its flow giving its route that rule instead, recorded."""
        self.flow_rules = dict([rule])
        self.install_new_version()

    def title_by_name(self, item, name):
        """A new version of the package, its flow titling an item by its name, recorded; the source calls the item that."""
        self.titled_by_name = True
        self.install_new_version()
        self.change_item(self.store_of(item), item, name=name)

    def install_without_precondition(self):
        """A new version of the package, its flow's code no longer saying clearance items need approval, recorded."""
        self.clearance_needs_approval = False
        self.install_new_version()

    def set_rate(self, rate):
        """The day's rate the route's transform turns prices into euros with, from now on."""
        (self.warehouse / RATE_FILE).write_text(rate, encoding="utf-8")
        self.world.screen.note("the day's rate is %s" % rate)

    # -- the source -------------------------------------------------------------------

    def _put(self, price):
        self.stores.setdefault(price.store, {})[price.item] = price
        self._changed_stores.add(price.store)

    def stock(self, store, count, first_item, prices=None):
        """The source has `count` items of the store, numbered from `first_item`, those in `prices` at that price."""
        for item in range(first_item, first_item + count):
            self._put(ItemPrice(item, store, (prices or {}).get(item, OTHER_PRICE)))

    def has_item(self, item):
        """Whether the source has the item, in any store."""
        return any(item in items for items in self.stores.values())

    def items_of_department(self, department):
        """The items of the department the source has, every store's, by number."""
        return sorted(item for items in self.stores.values() for item, price in items.items()
                      if price.department == department)  # fmt: skip

    def store_of(self, item):
        """The store the source has the item in."""
        return next(store for store, items in self.stores.items() if item in items)

    def change_item(self, store, item, **changes):
        """The item changes at the source: its price (text with two decimals), its unit or whether it is for sale."""
        self._put(replace(self.stores[store][item], **changes))

    def add_item(self, store, item, price):
        """The source has one more item of the store, at that price."""
        self._put(ItemPrice(item, store, price))

    def delete_item(self, item):
        """The item is deleted at the source."""
        store = self.store_of(item)
        self.removed = [self.stores[store].pop(item)]
        self._changed_stores.add(store)

    def last_items(self, store, count):
        """The store's `count` items with the highest numbers: never the ones the words name, which come first."""
        return sorted(self.stores[store])[-count:]

    def delete_items(self, store, count):
        """The store's last `count` items are deleted at the source."""
        self.removed = [self.stores[store].pop(item) for item in self.last_items(store, count)]
        self._changed_stores.add(store)

    def put_back_items(self):
        """The items deleted last are at the source again, as they were."""
        for price in self.removed:
            self._put(price)

    # -- reading and delivering --------------------------------------------------------

    def read_changed_stores(self):
        """`fcon data read --complete` of each store changed at the source since the last read."""
        for store in sorted(self._changed_stores):
            lines = [price.json_line() for _item, price in sorted(self.stores[store].items())]
            result = self.data.read_whole_slice(self.prices_dataset, ITEM, STORE, store, lines)
            self.deliveries.ended_well(result)
        self._changed_stores.clear()

    def deliver(self):
        """The prices read, then delivered to the tills; a delivery that waits for approval is no failure."""
        self.read_changed_stores()
        self.deliveries.ended_well(self.deliveries.deliver(TILLS))

    def stock_tills(self, store, count, first_item, prices=None):
        """As setup: `count` items of the store, numbered from `first_item`, read, delivered and at the tills."""
        self.stock(store, count, first_item, prices)
        self.deliver()
        held = self.items_held(store)
        assert held == count, "the tills have %d items of store %d, not %d" % (held, store, count)

    # -- what the tills hold --------------------------------------------------------------

    def _held(self):
        path = self.warehouse / HELD_FILE
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def items_held(self, store):
        """How many items of the store the tills have."""
        return len(self._held().get(str(store), {}))

    def price_held(self, item):
        """The item's price at the tills, or None when they lack it."""
        found = [items[str(item)] for items in self._held().values() if str(item) in items]
        return Decimal(found[0][PRICE]) if found else None

    def change_at_tills(self, store, item, price):
        """The store changes the item's price at its tills by hand."""
        held = self._held()
        held[str(store)][str(item)][PRICE] = price
        (self.warehouse / HELD_FILE).write_text(json.dumps(held), encoding="utf-8")
        self.world.screen.note("the store changed item %s to %s at its tills" % (item, price))

    def received(self):
        """Every change the tills were sent, in order: {"op", "item", "price"}."""
        path = self.warehouse / RECEIVED_FILE
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(line) for line in lines if line.strip()]

    def note_received(self):
        """What the tills are sent from now on is what `received_since` gives."""
        self._received_before = len(self.received())

    def received_since(self):
        """Every change the tills were sent since `note_received`, in order."""
        return self.received()[self._received_before :]

    def prices_received_since(self, item):
        """The item's prices the tills were sent since `note_received`, in order; None for a delete."""
        return [None if change[PRICE] is None else Decimal(change[PRICE])
                for change in self.received_since() if change[ITEM] == str(item)]  # fmt: skip
