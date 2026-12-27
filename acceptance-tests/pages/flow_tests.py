"""A developer's tests of a flow, written with the flow library's test kit: the
flow-testing scenarios.

A scenario's words say what the developer's test does; this page object turns
them into a project of the scenario's own, written in a folder of its own: the
flow as the developer wrote it (`shop_flows/flows.py`, with its real-looking
source and warehouse), a `conftest.py` that turns the kit's fixtures on, and one
test file. Then it runs pytest on that project with the workspace's Python and
flow library (`uv run --project <repo> python -m pytest`), the way the developer
does. A flow's test writes what it saw (what each route received and the ids
its destination gave, what was set aside, the holds, the ledger, the
deliveries, the clock) as JSON to a file; a connector-kit test passes or fails
with the kit's own message. A route can shape what it sends with one of the
route transforms written below, record by record or a block at a time as an
Arrow table, and a transform can look up another dataset the test gives the run
(`fcon_engine.run(..., lookups={dataset: {key: record}})`). Every code text and
phrase the steps rely on lives here.
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from pages.price_flow_test import PriceFlow
from support import stack

TIMEOUT_S = stack.COMMAND_TIMEOUT_S
TEST_FILE = "test_orders_sync.py"
SEEN_FILE = "seen.json"
NO_REAL_WAIT_S = 20  # a run that waited on its own clock takes seconds at most, never the minutes it waited

# The phrases of the kit, as the scenarios say them.
AT_TIMES = "%s is at %s %d times"
LOST_AFTER = "%s is lost when the read resumes after %s"

_CONFTEST = '''"""The project's test set-up: the flow library's test kit."""

pytest_plugins = ["fcon_sdk.testing.plugin"]
'''

# The scenario's flows module, as a developer writes it: the real connectors' names only.
_FLOWS = '''"""The shop's flows, as a developer writes them."""
from dataclasses import replace

import fcon_sdk as fc


class ShopDatabase(fc.Source):
    def __init__(self, table):
        self.table = table

    def read(self, ctx, pos, partition=None):
        raise RuntimeError("the test should give its own records")


class Warehouse(fc.Destination):
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        raise RuntimeError("the test should give its own warehouse")


orders = fc.Dataset("orders", source=ShopDatabase("shop.orders"), key="order_id", change=%(change)s)
flow = fc.Flow("%(flow)s", orders, to=[%(routes)s])
%(transforms)s'''

# The route transforms a developer attaches to a route, by what the scenarios say they do.
_TO_CENTS = '''

@flow.route("%(route)s").transform
def total_in_cents(change, ctx):
    return replace(change, record={**change.record, "total": int(change.record["total"] * 100)})
'''
_LEAVES_OUT_TEST_ORDERS = '''

@flow.route("%(route)s").transform
def no_test_orders(change, ctx):
    return fc.Skip if change.record.get("is_test") else change
'''
_ONE_LINE_PER_ITEM = '''

@flow.route("%(route)s").transform
def one_line_per_item(change, ctx):
    if change.op == "delete":
        return change
    order_id = change.record["order_id"]
    return [replace(change, record={"order_id": order_id, "item": item}) for item in change.record["items"]]
'''
_ONE_LINE_PER_ITEM_NO_DELETES = '''

@flow.route("%(route)s").transform
def one_line_per_item_keeping_history(change, ctx):
    if change.op == "delete":
        return fc.Skip
    order_id = change.record["order_id"]
    return [replace(change, record={"order_id": order_id, "item": item}) for item in change.record["items"]]
'''
_ONE_LINE_PER_ITEM_DELETING_CANCELLED = '''

@flow.route("%(route)s").transform
def one_line_per_item_deleting_cancelled(change, ctx):
    if change.op == "delete":
        return change
    if change.record.get("cancelled"):
        return fc.Delete()
    order_id = change.record["order_id"]
    return [replace(change, record={"order_id": order_id, "item": item}) for item in change.record["items"]]
'''
_ONE_LINE_PER_ITEM_DELETES_TOO = '''

@flow.route("%(route)s").transform
def one_line_per_item_deletes_too(change, ctx):
    order_id = change.record["order_id"]
    return [replace(change, record={"order_id": order_id, "item": item}) for item in change.record["items"]]
'''
_UNDER_MADE_KEY = '''

@flow.route("%(route)s").transform
def under_the_crm_key(change, ctx):
    record = change.record
    return replace(change, record={**record, "%(field)s": f"{record['customer_id']}-{record['order_id']}"})
'''
MADE_KEY_FIELD = "crm_key"  # where the made key travels in what the route sends
_WHOLE_TOTALS = '''

import pyarrow as pa
import pyarrow.compute as pc


@flow.route("%(route)s").transform_table
def whole_totals(table, ctx=None):
    at = table.schema.get_field_index("total")
    whole = pc.cast(pc.round(table["total"], round_mode="half_up"), pa.int64())
    return table.set_column(at, "total", whole)
'''
_ADDS_CUSTOMER_NAME = '''

@flow.route("%(route)s").transform
def with_customer_name(change, ctx):
    customer = ctx.lookup("%(dataset)s").get(str(change.record["customer_id"]))
    return replace(change, record={**change.record, "%(field)s": customer["name"]})
'''
CUSTOMERS = "customers"  # the dataset the CRM's transform looks up
CUSTOMER_NAME_FIELD = "customer_name"  # where the looked-up name travels in what the route sends

# A flow's test: memory records in, the runs the scenario asks for, what it saw out.
_FLOW_TEST = '''"""The test of the flow, with the kit's memory source and warehouse."""
import json
import time
from datetime import timedelta
from decimal import Decimal

from fcon_sdk.testing import Faults, FetchingMemorySource, MemoryDestination

from shop_flows.flows import flow


def order(order_id, total="12.00", updated_at=1, **more):
    return {"order_id": order_id, "total": Decimal(total), "updated_at": updated_at, **more}


def test_orders_sync(fcon_engine, fcon_clock):
    source = FetchingMemorySource([%(orders)s], key="order_id"%(cursor)s)  # a whole read asks it for what it lacks
    destinations = {%(destinations)s}
    runs = []
    run_with = {%(run_with)s}  # what else the test gives each run, such as other datasets' records
    started_at, started = time.monotonic(), fcon_clock.now()
%(steps)s
    seen = {
        "received": {
            name: [[each.op, each.key, each.change_id, each.record] for each in result.received(name)]
            for name in destinations
        },
        "earlier": {
            name: [[each.op, each.key, each.change_id, each.record] for run in runs[:-1] for each in run.received(name)]
            for name in destinations
        },
        "held": {name: list(destination.records.values()) for name, destination in destinations.items()},
        "dest_ids": {
            name: [each.dest_id for each in result.ledger(name) if each.status in ("applied", "already_current")]
            for name in destinations
        },
        "set_aside": [[each.key, each.reason] for each in result.set_aside("%(destination)s")],
        "holds": [[each.key, each.op] for each in result.holds("%(destination)s")],
        "ledger": [[each.attempt, each.key, each.idem_key] for each in result.ledger("%(destination)s")],
        "deliveries": [[each.state, each.reason] for each in result.deliveries("%(destination)s")],
        "clock_moved_s": (fcon_clock.now() - started).total_seconds(),
        "real_s": time.monotonic() - started_at,
    }
    with open("%(seen)s", "w", encoding="utf-8") as file:
        json.dump(seen, file, default=str)
'''

_RUN = (
    '    result = fcon_engine.run(flow, sources={"orders": source}, destinations=destinations, **run_with)\n'
    "    runs.append(result)\n"
)

# A connector kit's test of the developer's own destination.
_DESTINATION_TEST = '''"""The connector kit's check of the team's own destination."""
import fcon_sdk as fc
from fcon_sdk.testing import %(check)s


class Crm(fc.Destination):
    repeat_safe = "update_by_key"

    def __init__(self, name):
        super().__init__(name)
        self.rows = []

    def write_each(self, ctx, change):
%(write)s        return fc.Outcome("applied")


def test_the_crm_is_safe_to_send_to_again():
    crm = Crm("%(destination)s")
    orders = [{"order_id": each} for each in (%(orders)s)]
    %(check)s(crm, orders, lambda: [row["order_id"] for row in crm.rows], key="order_id")
'''

_ADDS_A_COPY = '''        self.rows.append({"order_id": change.key, **change.record})
'''
_UPDATES_BY_KEY = '''        self.rows = [row for row in self.rows if str(row["order_id"]) != change.key]
        self.rows.append({"order_id": change.key, **change.record})
'''

# A connector kit's test of the developer's own source.
_SOURCE_TEST = '''"""The connector kit's check of the team's own source."""
import fcon_sdk as fc
from fcon_sdk.testing import check_source_resumes


class Shop(fc.Source):
    """Reads the orders one at a time; the position is the last order id read."""

    orders = [%(orders)s]

    def read(self, ctx, pos, partition=None):
        later = [each for each in self.orders if pos is None or each > pos]
%(resume)s        for at, each in enumerate(later):
            yield fc.Block([{"order_id": each}], cursor=each, last=at == len(later) - 1)
        if not later:
            yield fc.Block(cursor=pos, last=True)


def test_the_shop_resumes_from_any_position():
    check_source_resumes(Shop(), key="order_id")
'''

_SKIPS_ONE = '''        if pos is not None:
            later = later[1:]
'''


class Outcome:
    """What one pytest run printed and how it ended, and what the flow's test saw."""

    def __init__(self, exit_code, output, timed_out, seen):
        self.exit_code = exit_code
        self.output = output
        self.timed_out = timed_out
        self.seen = seen

    def passed(self):
        return not self.timed_out and self.exit_code == 0

    def __repr__(self):
        return "pytest: exit %s%s\n%s" % (self.exit_code, " (timed out)" if self.timed_out else "", self.output)


class FlowTests:
    def __init__(self, world):
        self.world = world
        self.folder = None
        self.flow = "orders-sync"
        self.destination = "dw"  # the route the faults, set-asides, holds, ledger and deliveries are about
        self.destinations = ["dw"]
        self.transforms = []  # the route transforms' code
        self.orders = []  # each order's arguments, as the test's order() takes them
        self.items = {}  # each order's items, by order number, when it has some
        self.whole = False
        self.delete_cap = None
        self.lookups = {}  # other datasets' records the test gives the run: {dataset: {key: record}}
        self.faults = []
        self.steps = []  # the test's lines before it writes what it saw
        self.result = None
        self.kit = None  # the connector kit's test, when the scenario writes one
        self.price_flow = None  # the test of a flow of prices (pages/price_flow_test.py), when the scenario writes one

    # -- what the developer's test does ---------------------------------------

    def gives_orders(self, flow, orders, destinations, whole=False, delete_cap=None):
        """The flow, its orders (numbers, or from `an_order`) and its destinations (one name, or several)."""
        names = [destinations] if isinstance(destinations, str) else list(destinations)
        self.flow, self.destinations, self.destination = flow, names, names[0]
        self.orders = [each if isinstance(each, str) else "%d" % each for each in orders]
        self.whole, self.delete_cap = whole, delete_cap

    def gives_prices(self, flow, destination):
        """A flow of prices instead of orders, sent to the destination; gives what its test is written from."""
        self.price_flow = PriceFlow(flow, destination)
        return self.price_flow

    def an_order(self, order, total=None, test=False, items=(), customer=None):
        """One order's arguments: its number, and its total, test mark, items and customer when given."""
        more = [] if total is None else ["total=%r" % total]
        more += ["is_test=True"] if test else []
        more += ["items=%r" % list(items)] if items else []
        more += [] if customer is None else ["customer_id=%d" % customer]
        if items:
            self.items[order] = list(items)
        return ", ".join(["%d" % order, *more])

    def route_turns_total_into_cents(self, route):
        """The route's transform sends each order's total in cents."""
        self.transforms.append(_TO_CENTS % {"route": route})

    def route_leaves_out_test_orders(self, route):
        """The route's transform leaves out every test order."""
        self.transforms.append(_LEAVES_OUT_TEST_ORDERS % {"route": route})

    def route_splits_per_item(self, route):
        """The route's transform splits each order into one line per item."""
        self.transforms.append(_ONE_LINE_PER_ITEM % {"route": route})

    def route_splits_per_item_without_deletes(self, route):
        """The route's transform splits each order into one line per item and leaves out every delete."""
        self.transforms.append(_ONE_LINE_PER_ITEM_NO_DELETES % {"route": route})

    def route_splits_per_item_deleting_cancelled(self, route):
        """The route's transform splits each order into one line per item, and deletes a cancelled order with `Delete()`."""
        self.transforms.append(_ONE_LINE_PER_ITEM_DELETING_CANCELLED % {"route": route})

    def route_splits_per_item_deletes_too(self, route):
        """The route's transform splits every order into one line per item, a delete as well (a mistake)."""
        self.transforms.append(_ONE_LINE_PER_ITEM_DELETES_TOO % {"route": route})

    def route_sends_under_made_key(self, route):
        """The route's transform sends each order under a key of its own, "<customer>-<order>"."""
        self.transforms.append(_UNDER_MADE_KEY % {"route": route, "field": MADE_KEY_FIELD})

    def route_rounds_totals_as_table(self, route):
        """The route's table transform rounds every total of a block to a whole number, half up."""
        self.transforms.append(_WHOLE_TOTALS % {"route": route})

    def dataset_holds_customer(self, dataset, customer, name):
        """The test gives the run another dataset's record: the customer, by its number, with its name."""
        self.lookups.setdefault(dataset, {})[str(customer)] = {"customer_id": customer, "name": name}

    def route_adds_customer_name(self, route):
        """The route's transform looks up each order's customer and adds the customer's name."""
        names = {"route": route, "dataset": CUSTOMERS, "field": CUSTOMER_NAME_FIELD}
        self.transforms.append(_ADDS_CUSTOMER_NAME % names)

    def refuses(self, order, reason):
        self.faults.append("refuse={%r: %r}" % (str(order), reason))

    def asks_to_try_again(self, times, minutes):
        self.faults.append("retries=%d, retry_after=timedelta(minutes=%d)" % (times, minutes))

    def fails_for_good(self, reason):
        self.faults.append("fail=%r" % reason)

    def has_run(self):
        self.steps.append(_RUN)

    def changes_total(self, order):
        self.steps.append('    source.put(order(%d, total="15.00", updated_at=2))\n' % order)

    def changes_order(self, order, **fields):
        """The source's order gets those fields, with a later change time so a cursor read finds it."""
        given = next(each for each in self.orders if each.split(",")[0] == "%d" % order)
        more = "".join(", %s=%r" % (name, value) for name, value in fields.items())
        self.steps.append("    source.put(order(%s%s, updated_at=2))\n" % (given, more))

    def removes_item(self, order, item):
        """The source's order loses the item, with a later change time so a cursor read finds it."""
        self.items[order] = [each for each in self.items[order] if each != item]
        self.steps.append("    source.put(order(%d, items=%r, updated_at=2))\n" % (order, self.items[order]))

    def gone_from_source(self, order):
        self.steps.append("    source.remove(%r)\n" % str(order))

    def runs(self):
        if self.price_flow is not None:
            self._write_flows(self.price_flow.flows_code())
            return self._pytest(self.price_flow.test_code(SEEN_FILE), flows=True)
        self.has_run()
        return self._pytest(self._flow_test(), flows=True)

    # -- the connector kit ----------------------------------------------------

    def destination_adds_copies(self, destination, adds_copies):
        self.destination = destination
        self.kit = {"write": _ADDS_A_COPY if adds_copies else _UPDATES_BY_KEY}

    def kit_resends(self, check, orders):
        text = _DESTINATION_TEST % {
            "check": check,
            "write": self.kit["write"],
            "destination": self.destination,
            "orders": ", ".join(str(each) for each in orders),
        }
        return self._pytest(text)

    def source_gives(self, orders, skips_one):
        self.kit = {"orders": orders, "resume": _SKIPS_ONE if skips_one else ""}

    def kit_resumes(self):
        text = _SOURCE_TEST % {"orders": ", ".join(str(each) for each in self.kit["orders"]), "resume": self.kit["resume"]}
        return self._pytest(text)

    # -- running pytest -------------------------------------------------------

    def _flow_test(self):
        change = 'fc.Cursor("updated_at")'
        if self.whole:
            change = "fc.Full(delete_cap=%s)" % self.delete_cap if self.delete_cap is not None else "fc.Full()"
        if self.delete_cap == 1:
            change += ", allow_empty=True"  # deleting up to all of them: a read may find none left
        routes = ", ".join('Warehouse("%s")' % each for each in self.destinations)
        flows = {"change": change, "flow": self.flow, "routes": routes, "transforms": "".join(self.transforms)}
        self._write_flows(_FLOWS % flows)
        faults = "Faults(%s)" % ", ".join(self.faults)
        destinations = ", ".join(
            '"%s": MemoryDestination("%s"%s)' % (each, each, ", " + faults if each == self.destination else "")
            for each in self.destinations
        )
        return _FLOW_TEST % {
            "orders": ", ".join("order(%s)" % each for each in self.orders),
            "cursor": "" if self.whole else ', cursor="updated_at"',
            "destination": self.destination,
            "destinations": destinations,
            "run_with": '"lookups": %r' % self.lookups if self.lookups else "",
            "steps": "".join(self.steps),
            "seen": SEEN_FILE,
        }

    def _write_flows(self, code):
        """The project's flows module, with that code."""
        self._write("shop_flows/flows.py", code)
        self._write("shop_flows/__init__.py", '"""The shop\'s flows."""\n')

    def _write(self, name, text):
        if self.folder is None:
            self.folder = Path(tempfile.mkdtemp(prefix="fcon-flow-tests-"))
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _pytest(self, test_text, flows=False):
        self._write("conftest.py", _CONFTEST)
        self._write(TEST_FILE, test_text)
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", "-m", "pytest",
                   "-q", "-p", "no:cacheprovider", "--rootdir", str(self.folder), TEST_FILE]  # fmt: skip
        env = {key: value for key, value in os.environ.items() if not key.startswith("FCON_")}
        env["PYTHONPATH"] = str(self.folder)
        env["PYTHONIOENCODING"] = "utf-8"
        timed_out = False
        try:
            done = subprocess.run(  # noqa: S603 - our own uv, our own test
                command, cwd=str(self.folder), env=env, capture_output=True, text=True, encoding="utf-8",
                timeout=TIMEOUT_S)  # fmt: skip
            code, output = done.returncode, done.stdout + done.stderr
        except subprocess.TimeoutExpired as expired:
            timed_out, code, output = True, None, (expired.stdout or "") + (expired.stderr or "")
        seen_path = self.folder / SEEN_FILE
        seen = json.loads(seen_path.read_text(encoding="utf-8")) if flows and seen_path.exists() else None
        self.result = Outcome(code, output, timed_out, seen)
        self.world.screen.command("pytest %s" % TEST_FILE, output, code)
        return self.result

    def close(self):
        if self.folder is not None:
            shutil.rmtree(self.folder, ignore_errors=True)

    # -- what came back -------------------------------------------------------

    def _seen(self):
        if not self.result.passed() or self.result.seen is None:
            raise AssertionError("the flow's test did not pass: %r" % self.result)
        return self.result.seen

    def _received(self, route):
        """What the route received: (operation, key, change id, record) per change, in the order sent."""
        return [tuple(each) for each in self._seen()["received"][route]]

    def received(self, route, expected):
        """Why the route did not receive exactly those (operation, order) pairs, if it did not."""
        got = [(op, key) for op, key, _, _ in self._received(route)]
        wanted = [(op, str(order)) for op, order in expected]
        return None if got == wanted else "expected %r, got %r" % (wanted, got)

    def received_total(self, route, order, total):
        """Why the route did not receive the order once, with that total as the scenario writes it, if it did not."""
        got = [record for op, key, _, record in self._received(route) if op == "upsert" and key == str(order)]
        totals = [str(record.get("total")) for record in got]
        return None if totals == [total] else "expected order %s with a total of %s, got %r" % (order, total, got)

    def received_customer_name(self, route, order, name):
        """Why the route did not receive the order once, with that looked-up customer name, if it did not."""
        got = [record for op, key, _, record in self._received(route) if op == "upsert" and key == str(order)]
        names = [record.get(CUSTOMER_NAME_FIELD) for record in got]
        return None if names == [name] else "expected order %s with the customer name %r, got %r" % (order, name, got)

    def received_lines(self, route, lines):
        """Why the route did not receive exactly those lines ("<order> <item>"), each with its own change and id."""
        got = self._received(route)
        labels = ["%s %s" % (record.get("order_id"), record["item"]) if "item" in record else repr(record)
                  for _, _, _, record in got]  # fmt: skip
        if labels != list(lines):
            return "expected the lines %r, got %r" % (list(lines), labels)
        change_ids = [change_id for _, _, change_id, _ in got]
        if len(set(change_ids)) != len(lines):
            return "the lines share change ids: %r" % change_ids
        dest_ids = self._seen()["dest_ids"][route]
        return None if len(set(dest_ids)) == len(lines) else "the lines do not each have their own id: %r" % dest_ids

    def _line_ids(self, route):
        """The change id of each line ("<order> <item>") the route received in the earlier runs."""
        return {
            "%s %s" % (record.get("order_id"), record["item"]): change_id
            for op, _, change_id, record in (tuple(each) for each in self._seen()["earlier"][route])
            if op == "upsert" and "item" in record
        }

    def received_line_deletes(self, route, lines):
        """Why the route's deletes in the last run were not exactly those earlier lines', by their change ids."""
        known = self._line_ids(route)
        missing = [line for line in lines if line not in known]
        if missing:
            return "the earlier runs sent no lines %r: %r" % (missing, known)
        wanted = [known[line] for line in lines]
        got = [change_id for op, _, change_id, _ in self._received(route) if op == "delete"]
        return None if got == wanted else "expected deletes of %r (%r), got deletes of %r" % (list(lines), wanted, got)

    def still_holds_line(self, route, line):
        """Why the route does not hold that earlier line ("<order> <item>") after the last run, or deleted it then."""
        known = self._line_ids(route)
        if line not in known:
            return "the earlier runs sent no line %r: %r" % (line, known)
        held = ["%s %s" % (record.get("order_id"), record.get("item")) for record in self._seen()["held"][route]]
        if line not in held:
            return "expected %r to hold the line %r, it holds %r" % (route, line, held)
        deleted = [change_id for op, _, change_id, _ in self._received(route) if op == "delete"]
        return None if known[line] not in deleted else "the line %r was deleted: %r" % (line, deleted)

    def received_no_delete(self, route):
        """Why the route received a delete in the last run, if it did."""
        got = [change_id for op, _, change_id, _ in self._received(route) if op == "delete"]
        return None if not got else "expected no delete, got deletes of %r" % got

    def still_holds_order(self, route, order):
        """Why the route does not hold the order after the last run, if it does not."""
        held = [record.get("order_id") for record in self._seen()["held"][route]]
        return None if order in held else "expected %r to hold order %s, it holds %r" % (route, order, held)

    def received_delete_of_made_key(self, route, key):
        """Why the route's deletes in the last run were not one delete under that made key."""
        got = [(record or {}).get(MADE_KEY_FIELD) for op, _, _, record in self._received(route) if op == "delete"]
        return None if got == [key] else "expected one delete of %r, got deletes under %r" % (key, got)

    def holds(self, expected):
        got = [tuple(each) for each in self._seen()["holds"]]
        wanted = [(str(order), op) for order, op in expected]
        return None if got == wanted else "expected the holds %r, got %r" % (wanted, got)

    def set_aside(self, order, reason):
        got = self._seen()["set_aside"]
        return None if [str(order), reason] in got else "expected %r set aside for %r, got %r" % (order, reason, got)

    def attempts_with_one_key(self, order, attempts):
        sends = [each for each in self._seen()["ledger"] if each[1] == str(order)]
        if [each[0] for each in sends] != list(range(1, attempts + 1)):
            return "expected %d attempts of %s, got %r" % (attempts, order, sends)
        return None if len({each[2] for each in sends}) == 1 else "the keys differ: %r" % sends

    def clock_moved(self, minutes):
        seen = self._seen()
        if seen["clock_moved_s"] != minutes * 60:
            return "the clock moved %s s, not %d minutes" % (seen["clock_moved_s"], minutes)
        return None if seen["real_s"] < NO_REAL_WAIT_S else "the runs took %.1f s of real time" % seen["real_s"]

    def delivery_failed(self, reason):
        """Why the route's last delivery did not fail with a reason that says those words, if it did not."""
        got = [tuple(each) for each in self._seen()["deliveries"]]
        failed = bool(got) and got[-1][0] == "failed" and reason in (got[-1][1] or "")
        return None if failed else "expected the last delivery to fail saying %r, got %r" % (reason, got)

    def check_passed(self):
        return None if self.result.passed() else "expected the check to pass: %r" % self.result

    def check_failed_saying(self, words):
        if self.result.passed() or self.result.timed_out:
            return "expected the check to fail: %r" % self.result
        return None if "KitFailure" in self.result.output and words in self.result.output else (
            "expected the check to fail saying %r: %r" % (words, self.result))  # fmt: skip
