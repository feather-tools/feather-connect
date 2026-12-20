"""The events-and-readiness scenarios' project: the deliveries project
(pages/delivery_project.py, the same package "shop-orders" and its test
warehouse) with what these scenarios add to its code.

The orders come one of seven ways, as the scenario says:

- read from the source file (the deliveries project's own orders: split by shop
  and by the day they were ordered on, read whole);
- pushed by the shop as full events (`fc.Events()`, the record in each event);
- pushed as trigger events, which only name the order: the source's `fetch`
  asks a fake "shop system" for the order as it is now;
- read by a worker by their change time (`fc.Cursor`), with a look-back, from
  the same fake shop system;
- sent by the shop's webhook (webhooks): full events, signed with the secret
  "shop_webhook" of the connection "shop-orders" (`fc.Events(secret=...,
  signature="hmac-sha256")`), which the operator sets;
- pushed as full events by a shop whose system can list every order
  (`list_all()`), its flow on a schedule, so the hub compares them in full;
- read by a worker by their change time from a shop that says the day is closed
  (`fc.Block(closed_through=...)`), through the time in `closed-through.txt`.
  Its look-back is longer than the time since any day the scenarios name, so a
  read alone never counts a past day as read through: only the shop's word does.

The shop system is a JSON file in the scenario's folder (the warehouse's
folder), `shop-system.json`, by order number; the marker `shop-down` makes it
unreachable, and `asks.json` counts how many times each order was asked for.

On demand the project also declares the order lines (split by shop and by day,
read whole, going to the route "warehouse-lines"), the products (read by a
worker slowly, a block a second, until the marker `products-done` is put down,
going to the route "warehouse-products"), and the flows "daily-report" and
"hourly-report", which wait with `fc.Ready` (events-and-readiness design
decision 5) and send their own empty dataset to a warehouse route of their own.

Every file name, marker and dataset name the steps rely on lives here.
"""

import json
import time
from collections import Counter
from dataclasses import dataclass, field

from pages import delivery_project as dp

# The ways the orders come.
FROM_FILE, FULL_EVENTS, TRIGGER_EVENTS, BY_CHANGE_TIME = "file", "full events", "trigger events", "change time"
WEBHOOK, LISTED, CLOSING = "the shop's webhook", "events the shop can list in full", "a shop that closes the day"
SENT_WHOLE = (FULL_EVENTS, WEBHOOK, LISTED)  # the kinds whose events carry the whole record

# The shop's webhook (webhooks design decisions 2 and 3): its connection, its secret and its scheme.
WEBHOOK_CONNECTION = "shop-orders"
WEBHOOK_SECRET = "shop_webhook"
WEBHOOK_SIGNATURE = "hmac-sha256"
# The listed orders' schedule: daily at 03:00, so it never fires in a scenario; the scenario queues the run itself.
LISTED_SCHEDULE = "0 3 * * *"
# The closing shop's look-back: longer than the time since any day a scenario names (October 2026).
CLOSING_LOOK_BACK_HOURS = 400 * 24

# The other datasets and routes, by their names in the package.
ORDER_LINES = "order-lines"
LINES_ROUTE = dp.WAREHOUSE_LINES
LINES_FLOW = "order-lines-out"
LINE_KEY = "line_id"
PRODUCTS = "products"
PRODUCTS_FLOW = "products-out"
PRODUCTS_ROUTE = "warehouse-products"
DAILY_REPORT, HOURLY_REPORT = "daily-report", "hourly-report"
DAY, HOUR = "day", "hour"
TIME_ZONE = "UTC"  # the reports' periods, in the zone the orders' days are cut in
CHANGE_FIELD = "changed_at"
STATUS_FIELD = "status"

# The shop system's files and markers, in the warehouse's folder.
SHOP_SYSTEM = "shop-system.json"  # {"1001": {"order_id": 1001, "status": "paid"}, ...}
ASKS = "asks.json"  # {"1001": 1}: how many times the shop system was asked for each order
SHOP_DOWN = "shop-down"
SHOP_UNREACHABLE = "the shop's system could not be reached"
SHOP_REFUSES = "shop-refuses-"  # with an order's number: the shop's system refuses that order for good
SHOP_REFUSAL = "the order is archived"
PRODUCTS_DONE = "products-done"
CLOSED_THROUGH = "closed-through.txt"  # the time, ISO 8601, through which the closing shop says it is closed
SLOW_PRODUCT_BLOCKS = 300  # a block a second: five minutes, unless the scenario lets it end
POLL_S = 1.0

_IMPORTS = """
import time
from datetime import datetime, timedelta
"""

_SHOP_SYSTEM_CODE = '''

def _shop_records():
    """The orders the shop's system holds now, by their number as text."""
    path = FOLDER / "%(shop_system)s"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _count_asks(keys):
    """Each key asked for is counted in %(asks)s, so a scenario can tell how often the system was asked."""
    path = FOLDER / "%(asks)s"
    asks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for key in keys:
        asks[key] = asks.get(key, 0) + 1
    path.write_text(json.dumps(asks), encoding="utf-8")


class Shop(fc.Source):
    """The shop, pushing its orders as events: nothing is read from it."""


class ShopSystem(fc.Source):
    """The shop's system: fetches an order as it is now; an order it no longer has is deleted."""

    def fetch(self, ctx, keys):
        """The current order of each key, or Deleted(key); fails while the shop's system is down, for good if it refuses one."""
        _count_asks(keys)
        if _marker("%(shop_down)s").exists():
            raise ConnectionError("%(shop_unreachable)s")
        if any(_marker("%(shop_refuses)s" + key).exists() for key in keys):
            raise fc.Fail("%(shop_refusal)s")
        held = _shop_records()
        found = [held[key] for key in keys if key in held]
        yield fc.Block(found, deletes=[fc.Deleted(key) for key in keys if key not in held], last=True)


class WebhookShop(fc.Source):
    """The shop, sending its orders to the hub's webhook through the connection %(webhook_connection)s."""

    connection = "%(webhook_connection)s"


class ListingShop(fc.Source):
    """The shop, pushing its orders as events; its system can also list every order it holds."""

    def list_all(self, ctx):
        """Every order the shop's system holds now, in one last block."""
        ctx.log.info("listing every order of the shop's system")
        yield fc.Block(list(_shop_records().values()), last=True)


def _closed_through():
    """The time the shop says it is closed through, from %(closed_through)s, or None."""
    path = FOLDER / "%(closed_through)s"
    if not path.exists():
        return None
    return datetime.fromisoformat(path.read_text(encoding="utf-8").strip())


class ClosingShop(MemorySource):
    """The shop system's orders, read by their change time; its last block says through when the shop is closed."""

    def read(self, ctx, pos, partition=None):
        """The orders changed at or after the position; the last block carries the shop's closed-through time."""
        self.put(*_shop_records().values())
        closed = _closed_through()
        for block in super().read(ctx, pos, partition):
            if block.last and closed is not None:
                block = fc.Block(block.records, cursor=block.cursor, deletes=block.deletes, last=True,
                                 closed_through=closed)
            yield block


class ChangedOrders(MemorySource):
    """The shop system's orders, read by their change time afresh at each read."""

    def read(self, ctx, pos, partition=None):
        """The orders changed at or after the position, as the memory source reads its own."""
        self.put(*_shop_records().values())
        ctx.log.info("reading the shop system's orders by their change time")
        yield from super().read(ctx, pos, partition)
'''

_ORDERS_BY_KIND = {
    FULL_EVENTS: 'orders = fc.Dataset("%(orders)s", source=Shop(), key="order_id", change=fc.Events())',
    TRIGGER_EVENTS: 'orders = fc.Dataset("%(orders)s", source=ShopSystem(), key="order_id", change=fc.Events())',
    BY_CHANGE_TIME: (
        'orders = fc.Dataset("%(orders)s", source=ChangedOrders(key="order_id", cursor="%(change_field)s"),'
        ' key="order_id", change=fc.Cursor("%(change_field)s", overlap=timedelta(hours=%(look_back_hours)d)))'
    ),
    WEBHOOK: (
        'orders = fc.Dataset("%(orders)s", source=WebhookShop(), key="order_id",'
        ' change=fc.Events(secret=fc.Secret("%(webhook_secret)s"), signature="%(webhook_signature)s"))'
    ),
    # allow_empty: the one order of its slice the shop no longer lists empties that slice.
    LISTED: 'orders = fc.Dataset("%(orders)s", source=ListingShop(), key="order_id", change=fc.Events(), allow_empty=True)',
    CLOSING: (
        'orders = fc.Dataset("%(orders)s", source=ClosingShop(key="order_id", cursor="%(change_field)s"),'
        ' key="order_id", partition=[fc.ByValue("shop"), fc.ByDay("ordered_at")],'
        ' change=fc.Cursor("%(change_field)s", overlap=timedelta(hours=%(closing_look_back_hours)d)))'
    ),
}

_ORDERS_FLOW = '\norders_flow = fc.Flow("%(orders_flow)s", orders, to=[%(routes)s]%(schedule)s)\n'

_LINES_CODE = '''
order_lines = fc.Dataset("%(order_lines)s", source=MemorySource(key="%(line_key)s"), key="%(line_key)s",
                         partition=[fc.ByValue("shop"), fc.ByDay("ordered_at")], change=fc.Full())
order_lines_flow = fc.Flow("%(lines_flow)s", order_lines,
                           to=[fc.Route(Warehouse("%(lines_route)s"), name="%(lines_route)s")])
'''

_PRODUCTS_CODE = '''

class SlowProducts(fc.Source):
    """Products read slowly: a block a second, until the scenario puts down the marker %(products_done)s."""

    def read(self, ctx, pos, partition=None):
        """One product a second, then the last block."""
        ctx.log.info("reading the products")
        for number in range(%(slow_blocks)d):
            if _marker("%(products_done)s").exists():
                break
            time.sleep(1)
            yield fc.Block([{"product_id": number}], cursor={"offset": number + 1})
        yield fc.Block(cursor={"offset": -1}, last=True)


products = fc.Dataset("%(products)s", source=SlowProducts(), key="product_id", change=fc.Full(), allow_empty=True)
products_flow = fc.Flow("%(products_flow)s", products,
                        to=[fc.Route(Warehouse("%(products_route)s"), name="%(products_route)s")])
'''

_REPORT_CODE = '''
%(variable)s_rows = fc.Dataset("%(name)s-rows", source=MemorySource(key="row_id"), key="row_id", change=fc.Full(),
                               allow_empty=True)
%(variable)s = fc.Flow(
    "%(name)s",
    %(variable)s_rows,
    to=[fc.Route(Warehouse("%(name)s-out"), name="%(name)s-out")],
    when_ready=fc.Ready([%(waits_for)s], period="%(period)s", time_zone="%(time_zone)s"%(split)s%(quiet)s),
)
'''


@dataclass
class Report:
    """A report flow that waits for its data: what it waits for, per which period, split and quiet time."""

    name: str
    period: str
    waits_for: list[tuple[str, str | None]] = field(default_factory=list)  # (dataset variable, route or None)
    split: str | None = None
    quiet_s: int | None = None

    def code(self):
        """The flow's code, with its own empty dataset and route."""
        waits_for = ", ".join(
            variable if route is None else 'fc.Delivered(%s, route="%s")' % (variable, route)
            for variable, route in self.waits_for
        )
        return _REPORT_CODE % {
            "variable": self.name.replace("-", "_"), "name": self.name, "waits_for": waits_for, "period": self.period,
            "time_zone": TIME_ZONE, "split": ', split="%s"' % self.split if self.split else "",
            "quiet": ", quiet=timedelta(seconds=%d)" % self.quiet_s if self.quiet_s is not None else "",
        }  # fmt: skip


class EventsProject(dp.DeliveryProject):
    """The deliveries project, its orders pushed, fetched or read by change time, with reports that wait."""

    def __init__(self, world, catalog):
        super().__init__(world, catalog)
        self.orders_kind = FROM_FILE
        self.look_back_hours = 1
        self.readiness_lines = False  # the order lines split by shop and by day
        self.products = False
        self.reports = {}  # name -> Report

    # -- the code -----------------------------------------------------------------

    def _names(self):
        return {
            **super()._names(), "shop_system": SHOP_SYSTEM, "asks": ASKS, "shop_down": SHOP_DOWN,
            "shop_unreachable": SHOP_UNREACHABLE, "shop_refuses": SHOP_REFUSES, "shop_refusal": SHOP_REFUSAL,
            "change_field": CHANGE_FIELD, "look_back_hours": self.look_back_hours,
            "order_lines": ORDER_LINES, "line_key": LINE_KEY, "lines_route": LINES_ROUTE, "lines_flow": LINES_FLOW,
            "products": PRODUCTS,
            "products_flow": PRODUCTS_FLOW, "products_route": PRODUCTS_ROUTE, "products_done": PRODUCTS_DONE,
            "slow_blocks": SLOW_PRODUCT_BLOCKS, "webhook_connection": WEBHOOK_CONNECTION,
            "webhook_secret": WEBHOOK_SECRET, "webhook_signature": WEBHOOK_SIGNATURE, "closed_through": CLOSED_THROUGH,
            "closing_look_back_hours": CLOSING_LOOK_BACK_HOURS,
            "schedule": ', schedule="%s"' % LISTED_SCHEDULE if self.orders_kind == LISTED else "",
        }  # fmt: skip

    def _adds_nothing(self):
        return self.orders_kind == FROM_FILE and not (self.readiness_lines or self.products or self.reports)

    def _module(self, names):
        """The deliveries project's module, its orders as the scenario says, and what it added."""
        if self._adds_nothing():
            return super()._module(names)
        module = dp._MODULE_HEAD % names + _IMPORTS + _SHOP_SYSTEM_CODE % names  # noqa: SLF001 - the shared head
        if self.orders_kind == FROM_FILE:
            module += dp._ORDERS % names  # noqa: SLF001 - the deliveries project's own orders
        else:
            module += "\n\n" + _ORDERS_BY_KIND[self.orders_kind] % names + "\n" + _ORDERS_FLOW % names
        if self.readiness_lines:
            module += _LINES_CODE % names
        if self.products:
            module += _PRODUCTS_CODE % names
        for report in self.reports.values():
            module += report.code()
        return module

    # -- what the scenario declares ------------------------------------------------------

    def give_orders(self, kind, look_back_hours=1):
        """As setup: the orders coming as `kind` says, going to the warehouse, recorded."""
        self.orders_kind = kind
        self.look_back_hours = look_back_hours
        self.split = kind == FROM_FILE
        self._record()
        self.world.screen.note("%s %s recorded: the orders come as %s" % (dp.PACKAGE, self.version_text(), kind))

    def declare(self, orders_kind=None, lines=False, products=False, report=None):
        """The project's code as the scenario declares it, all at once: written and recorded when it is given."""
        if orders_kind is not None:
            self.orders_kind = orders_kind
            self.split = orders_kind == FROM_FILE
        self.readiness_lines = self.readiness_lines or lines
        self.products = self.products or products
        if report is not None:
            self.reports[report.name] = report

    def record_declared(self):
        """The declared project written at its next version and recorded."""
        self._record()
        self.world.screen.note("%s %s recorded: orders as %s%s%s%s" % (
            dp.PACKAGE, self.version_text(), self.orders_kind, ", order lines" if self.readiness_lines else "",
            ", slow products" if self.products else "",
            "".join(", the flow %s" % name for name in self.reports)))  # fmt: skip

    @property
    def lines_dataset_by_day(self):
        return self.full_name(ORDER_LINES)

    @property
    def products_dataset(self):
        return self.full_name(PRODUCTS)

    def flow_name(self, local):
        """A flow's full name in the catalog: 'shop-orders.daily-report'."""
        return self.full_name(local)

    # -- the shop's system -----------------------------------------------------------------

    def _shop_path(self):
        return self.warehouse / SHOP_SYSTEM

    def _shop_records(self):
        path = self._shop_path()
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def shop_holds(self, order_id, **fields):
        """The shop's system holds the order with those fields from now on."""
        records = self._shop_records()
        records[str(order_id)] = {"order_id": order_id, **fields}
        self._shop_path().write_text(json.dumps(records), encoding="utf-8")
        self.world.screen.note("the shop's system holds order %s: %r" % (order_id, fields))

    def shop_forgets(self, order_id):
        """The shop's system no longer has the order."""
        records = self._shop_records()
        records.pop(str(order_id), None)
        self._shop_path().write_text(json.dumps(records), encoding="utf-8")
        self.world.screen.note("the shop's system no longer has order %s" % order_id)

    def shop_holds_day(self, order_ids, shop, day):
        """The shop's system holds those orders of the shop, ordered and changed on that day at 09:00 UTC."""
        at = "%sT09:00:00+00:00" % day.isoformat()
        for order_id in order_ids:
            self.shop_holds(order_id, shop=shop, ordered_at=at, **{CHANGE_FIELD: at})

    def shop_closes_through(self, moment):
        """The closing shop says from now on that no more orders will come with a time before `moment`."""
        (self.warehouse / CLOSED_THROUGH).write_text(moment.isoformat(), encoding="utf-8")
        self.world.screen.note("the shop says it is closed through %s" % moment.isoformat())

    def sends_whole_records(self):
        """Whether the orders' events carry the whole order, rather than only naming it."""
        return self.orders_kind in SENT_WHOLE

    def shop_down(self):
        self._put(SHOP_DOWN)
        self.world.screen.note("the shop's system is down")

    def shop_refuses(self, order_id):
        """The shop's system refuses the order for good from now on: its fetch raises `fc.Fail`."""
        self._put(SHOP_REFUSES + str(order_id))
        self.world.screen.note("the shop's system refuses order %s for good" % order_id)

    def shop_back(self):
        self._take(SHOP_DOWN)
        self.world.screen.note("the shop's system is back")

    def asks_for(self, order_id):
        """How many times the shop's system was asked for the order."""
        path = self.warehouse / ASKS
        asks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return asks.get(str(order_id), 0)

    # -- what the warehouse holds -------------------------------------------------------------

    def status_held(self, order_id, route=dp.WAREHOUSE):
        """The statuses of the postings of the order on the route: one per posting."""
        return [posting.record.get(STATUS_FIELD) for posting in self.postings_of(order_id, route)]

    def _until(self, holds, within_s, what, route):
        """Why holds() never came true within_s, naming `what`, if it did not."""
        deadline = time.monotonic() + within_s
        while not holds():
            if time.monotonic() > deadline:
                postings = self.postings(route)
                return "the warehouse did not come to hold %s within %d s; it holds %d posting(s) on %s: %r" % (
                    what, within_s, len(postings), route, postings[:20])  # fmt: skip
            time.sleep(POLL_S)
        return None

    def holds_within(self, order_id, status, within_s, route=dp.WAREHOUSE):
        """Why the warehouse does not come to hold one posting of the order, with that status, if it does not."""
        return self._until(lambda: self.status_held(order_id, route) == [status], within_s,
                           "order %s, status %r" % (order_id, status), route)  # fmt: skip

    def deleted_within(self, order_id, within_s, route=dp.WAREHOUSE):
        """Why the warehouse still holds the order after within_s, if it does."""
        return self._until(lambda: not self.postings_of(order_id, route), within_s,
                           "no posting of order %s" % order_id, route)  # fmt: skip

    def holds_keys_within(self, keys, within_s, route=dp.WAREHOUSE):
        """Why the warehouse does not come to hold a posting of every key, if it does not."""
        wanted = {str(key) for key in keys}
        return self._until(lambda: wanted <= set(self.keys_held(route)), within_s,
                           "%d orders" % len(wanted), route)  # fmt: skip

    def asked_within(self, order_id, within_s):
        """Why the shop's system was not asked for the order within_s, if it was not."""
        deadline = time.monotonic() + within_s
        while self.asks_for(order_id) < 1:
            if time.monotonic() > deadline:
                return "the shop's system was not asked for order %s within %d s" % (order_id, within_s)
            time.sleep(POLL_S)
        return None

    def written_more_than_once(self, keys, route=dp.WAREHOUSE):
        """The keys among `keys` the warehouse wrote other than once, with how many times."""
        path = self.warehouse / dp.WRITES
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        counts = Counter(json.loads(line)["key"] for line in lines if line.strip() and json.loads(line)["route"] == route)
        return {str(key): counts[str(key)] for key in keys if counts[str(key)] != 1}
