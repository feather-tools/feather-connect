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
  (`list_all()`) and fetch one, its flow on a schedule, so the hub compares
  them in full;
- pushed as trigger events, fetched from a shop whose system says the day is
  closed (`fc.Block(closed_through=...)` on each block its `fetch` gives),
  through the time in `closed-through.txt`. The reports that wait for these
  orders get a quiet time of an hour, so the events alone never count a day as
  read through in a scenario: only the shop's word does.

The newest-version-wins change adds five more ways:

- pushed as trigger events by a shop whose system can also list every order
  (`list_all()` beside `fetch`), its flow on a schedule: the comparison the
  hub makes safe beside the events. Its list can be held part way: with the
  marker `list-held` it gives every order it has in a first block, puts down
  `list-given` once the hub has stored that block, and gives its last block
  only once the scenario takes the marker away;
- pushed as full events by a shop that can list but not fetch, its flow on no
  schedule (the operator gives it one);
- read in full (`fc.Full()`) from the shop's system, which can also fetch an
  order by its key: its list leaves out the orders `list-leaves-out.json`
  names, which it still has, and its fetch fails for now on an order with the
  marker `shop-fails-<order>`;
- the same, read through the budget "shop-api": each fetch is one call to the
  scenario's stub shop (support/shop_api.py), however many orders it asks for;
- read in full from a source that can only list.

The several-triggers change (#207) adds polled orders that take more triggers: read by
their change time (`fc.Cursor`) from the shop's system, which also fetches an order by its
key and lists every order (`list_all()`, held by the marker `list-held` as above); with
the shop's webhook (`pushes=fc.Events(...)`, its secret on the connection "shop-orders"),
with a full comparison every night (`compare=fc.Compare(schedule=...)`), or both; or spread
over two slices by their keys (`fc.ByKeyHash(2)`). It also adds pushed orders the shop can list
and fetch, spread over four slices by their keys. Each read and each list of the shop's system is a
line of `calls.txt`, so a scenario can tell how often the system was asked.

The shop system is a JSON file in the scenario's folder (the warehouse's
folder), `shop-system.json`, by order number; the marker `shop-down` makes it
unreachable, and `asks.json` counts how many times each order was asked for.
A fetch can be held too: with the marker `fetch-held-<order>` a fetch asking
for that order puts down `fetch-waiting-<order>` and answers only once the
marker is taken away, with the order as the shop's system holds it then.

On demand the project also declares the order lines (split by shop and by day,
read whole, going to the route "warehouse-lines"), the products (read by a
worker slowly, a block a second, until the marker `products-done` is put down,
going to the route "warehouse-products"), and the flows "daily-report" and
"hourly-report", which wait with `fc.Ready` (events-and-readiness design
decision 5) and send their own empty dataset to a warehouse route of their own.

Every file name, marker and dataset name the steps rely on lives here.
"""

import hashlib
import json
import time
from collections import Counter
from datetime import UTC, datetime
from dataclasses import dataclass, field

from pages import delivery_project as dp
from support.shop_api import ShopApi

# The ways the orders come.
FROM_FILE, FULL_EVENTS, TRIGGER_EVENTS, BY_CHANGE_TIME = "file", "full events", "trigger events", "change time"
WEBHOOK, LISTED, CLOSING = "the shop's webhook", "events the shop can list in full", "a shop that closes the day"
LISTED_FETCHING = "trigger events the shop can list in full and fetch"
LISTED_UNSCHEDULED = "events the shop can list in full, on no schedule"
READ_FETCHING = "a full read of a shop that can fetch"
READ_BUDGETED = "a full read of a shop that can fetch, through a budget"
READ_LISTING = "a full read of a source that can only list"
# several-triggers (#207): polled orders that take more triggers, and pushed orders spread over four slices.
POLLED_PUSHED_COMPARED = "orders polled every minute, pushed by the shop's webhook and compared every night"
POLLED_PUSHED = "orders polled, pushed by the shop's webhook"
POLLED_COMPARED = "orders polled every minute and compared every night"
POLLED_SPREAD = "orders polled, spread over two slices by their keys"
LISTED_SPREAD = "trigger events the shop can list in full and fetch, spread over four slices"
POLLED = (POLLED_PUSHED_COMPARED, POLLED_PUSHED, POLLED_COMPARED, POLLED_SPREAD)  # read by their change time
SENT_WHOLE = (FULL_EVENTS, WEBHOOK, LISTED, LISTED_UNSCHEDULED)  # the kinds whose events carry the whole record
READ_IN_FULL = (READ_FETCHING, READ_BUDGETED, READ_LISTING)  # the kinds a run reads in full
BUDGET = "shop-api"  # the budget a budgeted read's fetches go through
# What a comparison of pushed data refused for want of `fetch` says (design decision 6, the check's own words).
COMPARISON_NEEDS_FETCH = ("fetch", "key")
# What a read in full says when its list was incomplete (design decision 7): "the source's list is incomplete: 73 of the
# first 100 records it left out are still there. Nothing was changed. Check the source, then run it again."
LIST_INCOMPLETE = ("list is incomplete", "Check the source")
# What a read in full logs of the records it lacked and could not settle (design decision 7): how many, and why.
MISSING_UNCHECKED = ("1 record", "missing", "could not be checked")
MISSING_NOT_DELETED = ("1 record", "missing", "not deleted", "fetch")

# The shop's webhook (webhooks design decisions 2 and 3): its connection, its secret and its scheme.
WEBHOOK_CONNECTION = "shop-orders"
WEBHOOK_SECRET = "shop_webhook"
WEBHOOK_SIGNATURE = "hmac-sha256"
# The listed orders' schedule: daily at 03:00, so it never fires in a scenario; the scenario queues the run itself.
LISTED_SCHEDULE = "0 3 * * *"
# The polled orders' schedules (#207), as the code writes them and the dataset's page shows them.
EVERY_MINUTE = "every 1m"
NIGHTLY = "0 2 * * *"  # the full comparison, every night at 2 o'clock
NIGHTLY_AT_3 = "0 3 * * *"  # the operator's: every night at 3 o'clock
# The flow's schedule of each kind the code puts on one.
SCHEDULE_OF = {
    LISTED: LISTED_SCHEDULE, LISTED_FETCHING: LISTED_SCHEDULE, LISTED_SPREAD: LISTED_SCHEDULE,
    POLLED_PUSHED_COMPARED: EVERY_MINUTE, POLLED_COMPARED: EVERY_MINUTE,
    POLLED_PUSHED: LISTED_SCHEDULE, POLLED_SPREAD: LISTED_SCHEDULE,
}  # fmt: skip
SPREAD_SLICES, POLLED_SPREAD_SLICES = 4, 2
SLICES_OF = {LISTED_SPREAD: SPREAD_SLICES, POLLED_SPREAD: POLLED_SPREAD_SLICES}  # the kinds spread by their keys


def bucket_of(key, slices):
    """The bucket of a spread over `slices` a key belongs to, by the flow library's rule for `fc.ByKeyHash`
    (`fcon_sdk.core.partitions`): the first 8 bytes of the key's SHA-256, modulo the number of slices. Worked out
    here, apart from the product."""
    return int.from_bytes(hashlib.sha256(str(key).encode()).digest()[:8], "big") % slices
# The quiet time of a report waiting for the closing shop's orders: longer than any scenario waits.
CLOSING_QUIET_S = 3600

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
LIST_HELD = "list-held"  # the listing shop's list, once read, waits while this marker is down
LIST_GIVEN = "list-given"  # put down by the listing shop once it has read its orders for the list
FETCH_HELD = "fetch-held-"  # with an order's number: a fetch asking for it waits while this marker is down
FETCH_WAITING = "fetch-waiting-"  # with an order's number: put down while a held fetch waits
SHOP_FAILS = "shop-fails-"  # with an order's number: the shop's system fails for now when asked for it
SHOP_FAILURE = "the shop's system failed on the order"
LEFT_OUT = "list-leaves-out.json"  # the orders the shop's list leaves out, which it still has
CLOSED_THROUGH = "closed-through.txt"  # the time, ISO 8601, through which the closing shop says it is closed
CALLS = "calls.txt"  # one line per read ("read") or list ("list") of the shop's system
READ_CALL, LIST_CALL = "read", "list"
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


def _wait_while_held(keys):
    """A fetch asking for an order whose marker %(fetch_held)s<order> is down waits until it is taken away."""
    for key in keys:
        if _marker("%(fetch_held)s" + key).exists():
            _marker("%(fetch_waiting)s" + key).write_text("", encoding="utf-8")
            while _marker("%(fetch_held)s" + key).exists():
                time.sleep(0.2)
            _marker("%(fetch_waiting)s" + key).unlink(missing_ok=True)


class ShopSystem(fc.Source):
    """The shop's system: fetches an order as it is now; an order it no longer has is deleted."""

    def fetch(self, ctx, keys):
        """The current order of each key, or Deleted(key); fails while the shop's system is down, for now on an
        order it fails on, for good if it refuses one; waits first while one of the orders is held."""
        _count_asks(keys)
        _wait_while_held(keys)
        if _marker("%(shop_down)s").exists():
            raise ConnectionError("%(shop_unreachable)s")
        if any(_marker("%(shop_fails)s" + key).exists() for key in keys):
            raise ConnectionError("%(shop_failure)s")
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
        """Every order the shop's system holds now, in one last block; each list is a line of %(calls)s."""
        ctx.log.info("listing every order of the shop's system")
        _append("%(calls)s", "%(list_call)s")
        yield fc.Block(list(_shop_records().values()), last=True)


class FetchingListingShop(ListingShop, ShopSystem):
    """The listing shop, which also fetches orders as ShopSystem does: a comparison of pushed data needs fetch
    (newest-version-wins, decision 6)."""


class ListingShopSystem(ShopSystem):
    """The shop's system, fetching orders as ShopSystem does; it can also list every order it holds, and its
    answer can be held by the marker %(list_held)s, read but not yet handed to the hub."""

    def list_all(self, ctx):
        """Every order the shop's system holds when asked; held, once read, until let go: the hub stores it after."""
        ctx.log.info("listing every order of the shop's system")
        records = list(_shop_records().values())
        if _marker("%(list_held)s").exists():
            _marker("%(list_given)s").write_text("", encoding="utf-8")  # the shop has read its orders: it answered
            while _marker("%(list_held)s").exists():
                time.sleep(0.2)
        yield fc.Block(records, last=True)


def _left_out():
    """The orders the shop's list leaves out, by their number as text."""
    path = FOLDER / "%(left_out)s"
    return set(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else set()


class FullShop(ShopSystem):
    """The shop's system read in full: its list leaves out the orders %(left_out)s names; it fetches as ShopSystem."""

    def read(self, ctx, pos, partition=None):
        """Every order the shop's system holds but those its list leaves out, in one last block."""
        ctx.log.info("reading every order of the shop's system")
        left_out = _left_out()
        yield fc.Block([record for key, record in _shop_records().items() if key not in left_out], last=True)


class BudgetedShop(FullShop):
    """The shop's system read in full through the budget %(budget)s: each fetch is one call to the stub shop."""

    def fetch(self, ctx, keys):
        """The orders, as FullShop fetches them, after one call to the stub shop for all of them."""
        answer = ctx.http.request("GET", %(shop_api)r + "/orders?count=%%d" %% len(keys))
        if answer.status != 200:
            raise fc.Fail("the shop answered %%d" %% answer.status)
        yield from super().fetch(ctx, keys)


class ListingSource(fc.Source):
    """The shop's system read in full by a source that can only list: it cannot fetch an order by its key."""

    def read(self, ctx, pos, partition=None):
        """Every order the shop's system holds, in one last block."""
        ctx.log.info("reading every order of the shop's system")
        yield fc.Block(list(_shop_records().values()), last=True)


def _closed_through():
    """The time the shop says it is closed through, from %(closed_through)s, or None."""
    path = FOLDER / "%(closed_through)s"
    if not path.exists():
        return None
    return datetime.fromisoformat(path.read_text(encoding="utf-8").strip())


class ClosingShop(ShopSystem):
    """The shop's system, fetching orders as ShopSystem does; each block says through when the shop is closed."""

    def fetch(self, ctx, keys):
        """The current order of each key, or Deleted(key), with the shop's closed-through time."""
        closed = _closed_through()
        for block in super().fetch(ctx, keys):
            yield fc.Block(block.records, deletes=block.deletes, last=block.last, closed_through=closed)


class ChangedOrders(MemorySource):
    """The shop system's orders, read by their change time afresh at each read."""

    def read(self, ctx, pos, partition=None):
        """The orders changed at or after the position, as the memory source reads its own."""
        self.put(*_shop_records().values())
        ctx.log.info("reading the shop system's orders by their change time")
        yield from super().read(ctx, pos, partition)


class PolledShop(ChangedOrders):
    """The shop's system polled by change time, each read a line of %(calls)s; it fetches an order as ShopSystem
    does, and lists every order it holds, each list a line of %(calls)s, held once read by the marker %(list_held)s."""

    def read(self, ctx, pos, partition=None):
        """The orders changed at or after the position, as ChangedOrders reads them."""
        _append("%(calls)s", "%(read_call)s")
        yield from super().read(ctx, pos, partition)

    def fetch(self, ctx, keys):
        """The current order of each key, or Deleted(key), as ShopSystem fetches them."""
        yield from ShopSystem.fetch(self, ctx, keys)

    def list_all(self, ctx):
        """Every order the shop's system holds when asked, in one last block; held, once read, until let go."""
        ctx.log.info("listing every order of the shop's system")
        _append("%(calls)s", "%(list_call)s")
        records = list(_shop_records().values())
        if _marker("%(list_held)s").exists():
            _marker("%(list_given)s").write_text("", encoding="utf-8")
            while _marker("%(list_held)s").exists():
                time.sleep(0.2)
        yield fc.Block(records, last=True)


class PushingPolledShop(PolledShop):
    """The polled shop, which also sends the hub a notice through its webhook, on the connection %(webhook_connection)s."""

    connection = "%(webhook_connection)s"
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
    LISTED: 'orders = fc.Dataset("%(orders)s", source=FetchingListingShop(), key="order_id", change=fc.Events(),'
    " allow_empty=True)",
    CLOSING: 'orders = fc.Dataset("%(orders)s", source=ClosingShop(), key="order_id", change=fc.Events())',
    # One bucket: one read lists the orders, so a list held part way holds one of the worker's task slots, not all.
    LISTED_FETCHING: (
        'orders = fc.Dataset("%(orders)s", source=ListingShopSystem(), key="order_id", change=fc.Events(),'
        " partition=fc.ByKeyHash(1), allow_empty=True)"
    ),
    LISTED_UNSCHEDULED: (
        'orders = fc.Dataset("%(orders)s", source=ListingShop(), key="order_id", change=fc.Events(), allow_empty=True)'
    ),
    READ_FETCHING: 'orders = fc.Dataset("%(orders)s", source=FullShop(), key="order_id", change=fc.Full(), allow_empty=True)',
    READ_BUDGETED: (
        'orders = fc.Dataset("%(orders)s", source=BudgetedShop(), key="order_id", change=fc.Full(), allow_empty=True,'
        ' budget="%(budget)s")'
    ),
    READ_LISTING: 'orders = fc.Dataset("%(orders)s", source=ListingSource(), key="order_id", change=fc.Full(), allow_empty=True)',
    LISTED_SPREAD: (
        'orders = fc.Dataset("%(orders)s", source=FetchingListingShop(), key="order_id", change=fc.Events(),'
        " partition=fc.ByKeyHash(%(spread_slices)d), allow_empty=True)"
    ),
}

# The polled orders (#207): read by their change time, with what each kind adds after the cursor.
_POLLED_ORDERS = (
    'orders = fc.Dataset("%(orders)s", source=%(polled_source)s(key="order_id", cursor="%(change_field)s"),'
    ' key="order_id", change=fc.Cursor("%(change_field)s", overlap=timedelta(hours=%(look_back_hours)d))%(adds)s)'
)
_PUSHES = ', pushes=fc.Events(secret=fc.Secret("%(webhook_secret)s"), signature="%(webhook_signature)s")'
_COMPARE = ', compare=fc.Compare(schedule="%(nightly)s")'
_SPREAD_BY_KEY = ", partition=fc.ByKeyHash(%(polled_spread_slices)d)"
_POLLED_ADDS = {
    POLLED_PUSHED_COMPARED: _PUSHES + _COMPARE, POLLED_PUSHED: _PUSHES, POLLED_COMPARED: _COMPARE,
    POLLED_SPREAD: _SPREAD_BY_KEY,
}  # fmt: skip

_ORDERS_FLOW = '\norders_flow = fc.Flow("%(orders_flow)s", orders, to=[%(routes)s]%(schedule)s)\n'

# The budgeted read's warehouse, whose mass-delete limit is above its 250 deletes of 1,000: that scenario is about the
# budget, so its deletes go without waiting for approval.
_ROUTE_ABOVE_ITS_DELETES = (
    'fc.Route(Warehouse("%(name)s"), name="%(name)s",'
    ' approval=fc.Approval(mass_delete=fc.MassDelete(number=500, share="50%%")))'
)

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
        self._shop_api = None  # the stub shop a budgeted read calls (support/shop_api.py), started when first needed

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
            "schedule": ', schedule="%s"' % SCHEDULE_OF[self.orders_kind] if self.orders_kind in SCHEDULE_OF else "",
            "calls": CALLS, "read_call": READ_CALL, "list_call": LIST_CALL, "nightly": NIGHTLY,
            "spread_slices": SPREAD_SLICES, "polled_spread_slices": POLLED_SPREAD_SLICES,
            "polled_source": "PushingPolledShop" if self.orders_kind in (POLLED_PUSHED, POLLED_PUSHED_COMPARED)
            else "PolledShop",
            "list_held": LIST_HELD, "list_given": LIST_GIVEN, "fetch_held": FETCH_HELD, "fetch_waiting": FETCH_WAITING,
            "shop_fails": SHOP_FAILS, "shop_failure": SHOP_FAILURE, "left_out": LEFT_OUT, "budget": BUDGET,
            "shop_api": self.shop_api.address() if self.orders_kind == READ_BUDGETED else "",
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
            if self.orders_kind == READ_BUDGETED:
                names = {**names, "routes": _ROUTE_ABOVE_ITS_DELETES % {"name": dp.WAREHOUSE}}
            module += "\n\n" + self._orders_code(names) + "\n" + _ORDERS_FLOW % names
        if self.readiness_lines:
            module += _LINES_CODE % names
        if self.products:
            module += _PRODUCTS_CODE % names
        for report in self.reports.values():
            module += report.code()
        return module

    def _orders_code(self, names):
        """The orders' dataset, as its kind says."""
        if self.orders_kind in POLLED:
            return _POLLED_ORDERS % {**names, "adds": _POLLED_ADDS[self.orders_kind] % names}
        return _ORDERS_BY_KIND[self.orders_kind] % names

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
        """The shop's system holds the order with those fields from now on; a polled order changed now."""
        if self.orders_kind in POLLED:
            fields = {**fields, CHANGE_FIELD: datetime.now(UTC).isoformat()}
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

    def declare_closing_shop(self):
        """The orders fetched from a shop that closes the day; every report waiting gets CLOSING_QUIET_S."""
        self.declare(orders_kind=CLOSING)
        for report in self.reports.values():
            report.quiet_s = CLOSING_QUIET_S

    def shop_holds_day(self, order_ids, shop, at):
        """The shop's system holds those orders of the shop, ordered at `at` (an aware datetime)."""
        for order_id in order_ids:
            self.shop_holds(order_id, shop=shop, ordered_at=at.isoformat())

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

    def calls_of(self, kind):
        """How many times the shop's system was read (READ_CALL) or listed (LIST_CALL)."""
        path = self.warehouse / CALLS
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return sum(1 for line in lines if line.strip() == kind)

    @property
    def polled(self):
        """Whether the orders are read by their change time, the poll being a run of their flow."""
        return self.orders_kind in POLLED

    def asks_for(self, order_id):
        """How many times the shop's system was asked for the order."""
        path = self.warehouse / ASKS
        asks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return asks.get(str(order_id), 0)

    # -- newest-version-wins: the list and the fetches held, the list's gaps, the stub shop -------

    @property
    def shop_api(self):
        """The stub shop a budgeted read's fetches call, started when first needed."""
        if self._shop_api is None:
            self._shop_api = ShopApi()
        return self._shop_api

    def close(self):
        if self._shop_api is not None:
            self._shop_api.close()
        super().close()

    def hold_list(self):
        """From now on the listing shop's list waits after its first block, until let go."""
        self._take(LIST_GIVEN)
        self._put(LIST_HELD)
        self.world.screen.note("the shop's list will be held once read")

    def list_given_within(self, within_s):
        """Why the shop had not read its orders for the held list within_s, if it had not."""
        return self._marker_within(LIST_GIVEN, within_s, "the shop's system was not asked for its list")

    def let_list_go(self):
        self._take(LIST_HELD)
        self.world.screen.note("the shop's list is let go")

    def hold_fetch(self, order_id):
        """From now on a fetch asking for the order waits, until let go."""
        self._put(FETCH_HELD + str(order_id))
        self.world.screen.note("a fetch of order %s will be held" % order_id)

    def fetch_waiting_within(self, order_id, within_s):
        """Why no fetch of the order came to wait within_s, if none did."""
        return self._marker_within(FETCH_WAITING + str(order_id), within_s,
                                   "the shop's system was not asked for order %s" % order_id)  # fmt: skip

    def let_fetch_go(self, order_id):
        self._take(FETCH_HELD + str(order_id))
        self.world.screen.note("the fetch of order %s is let go" % order_id)

    def _marker_within(self, name, within_s, what):
        deadline = time.monotonic() + within_s
        while not self._marker(name).exists():
            if time.monotonic() > deadline:
                return "%s within %d s" % (what, within_s)
            time.sleep(POLL_S)
        return None

    def shop_holds_orders(self, order_ids, status="paid"):
        """The shop's system holds those orders, each with that status, written at once."""
        records = self._shop_records()
        records.update({str(order_id): {"order_id": order_id, STATUS_FIELD: status} for order_id in order_ids})
        self._shop_path().write_text(json.dumps(records), encoding="utf-8")
        self.world.screen.note("the shop's system holds %d more orders" % len(order_ids))

    def shop_forgets_orders(self, order_ids):
        """The shop's system no longer has those orders."""
        records = self._shop_records()
        for order_id in order_ids:
            records.pop(str(order_id), None)
        self._shop_path().write_text(json.dumps(records), encoding="utf-8")
        self.world.screen.note("the shop's system no longer has %d orders" % len(order_ids))

    def list_leaves_out(self, order_ids):
        """The shop's list leaves out those orders from now on, which its system still has."""
        (self.warehouse / LEFT_OUT).write_text(json.dumps([str(each) for each in order_ids]), encoding="utf-8")
        self.world.screen.note("the shop's list leaves out %d orders it still has" % len(order_ids))

    def shop_fails_on(self, order_id):
        """The shop's system fails for now whenever it is asked for the order."""
        self._put(SHOP_FAILS + str(order_id))
        self.world.screen.note("the shop's system fails whenever it is asked for order %s" % order_id)

    def all_asks(self):
        """How many times the shop's system was asked for each order, by its number as text."""
        path = self.warehouse / ASKS
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def asks_come_to(self, order_id, count, within_s):
        """Why the shop's system was not asked for the order exactly `count` times within_s, if it was not."""
        deadline = time.monotonic() + within_s
        while self.asks_for(order_id) < count and time.monotonic() < deadline:
            time.sleep(POLL_S)
        asked = self.asks_for(order_id)
        return None if asked == count else "the shop's system was asked for order %s %d times, not %d" % (
            order_id, asked, count)  # fmt: skip

    def statuses_sent(self, order_id, route=dp.WAREHOUSE):
        """The status of each change of the order the warehouse wrote, in order (None for a delete)."""
        path = self.warehouse / dp.WRITES
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
            if path.exists() else []  # fmt: skip
        return [each.get("status") for each in lines if each["route"] == route and each["key"] == str(order_id)]

    def holds_count_within(self, count, within_s, route=dp.WAREHOUSE):
        """Why the warehouse does not come to hold exactly `count` orders within_s, if it does not."""
        return self._until(lambda: len(set(self.keys_held(route))) == count, within_s, "%d orders" % count, route)

    def holds_only_within(self, keys, within_s, route=dp.WAREHOUSE):
        """Why the warehouse does not come to hold those orders and no other within_s, if it does not."""
        wanted = {str(key) for key in keys}
        return self._until(lambda: set(self.keys_held(route)) == wanted, within_s,
                           "orders %s only" % ", ".join(sorted(wanted)), route)  # fmt: skip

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
