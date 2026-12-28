"""The deliveries scenarios' project: a package of the scenario's own whose
orders go to a test warehouse, and the warehouse itself.

This page object writes the project into a folder of the scenario's own, laid
out as `fcon new` lays one out (`pyproject.toml`, `fcon.toml`, `src/shop_orders/`):
the orders dataset (key `order_id`, split by shop and by the day it was ordered
on) with its route "warehouse", and on demand the route "ledger", the route
"warehouse" replacing whole slices, and the order-lines dataset (key `line_id`)
with its route "warehouse-lines", whose parent is the order on "warehouse".
The project is built with `fcon build` and the catalog file it writes is
recorded with `fcon catalog record` (through the catalog's page object), so
the datasets and routes come from the catalog as a developer's do.

The warehouse is a test destination (`fc.Destination`) that keeps each
posting as a JSON file under `postings/<route>/`, in a folder the scenario
owns; it gives each new posting an id of its own ("W-..."), updates the posting
of the id the hub hands back, and replaces the posting of an idempotency key
sent again, so a resend never duplicates. Marker files in `markers/`, put
there by this page object, make it misbehave: down (every block fails, the
warehouse could not be reached), refuse a key with a reason, fail every block
of a slice, already hold a key (answered as already current), and kill its own
process after writing a first block, or before writing a second. It can
reverse: a reversed posting is removed. One more marker makes the next block
it is given ask to be tried again (a `Retry`), once, and another makes it slow
to answer for one key, once: the first block with that key waits, its
write begun, until the scenario lets it go (several-triggers, #207).

For the pinned-lookup scenarios (route-transforms) the project can instead
keep its orders in one slice ("All"), read by a worker from a JSON-lines file
of the scenario's folder, and declare the dataset "customers" (key
`customer_id`), which a transform looks up to add each order's customer name:
the route "crm"'s transform, or the orders' own dataset transform.

The posting files, the marker names and every text the steps rely on live here.
"""

import json
import shutil
import subprocess
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

from pages.data_commands import day_of, slice_name
from pages.package_index import DevelopersIndex
from support import stack

PACKAGE = "shop-orders"
MODULE = "shop_orders"
FIRST_VERSION = (0, 1, 0)  # a new version installed is 0.2.0, then 0.3.0
ORDERS = "orders"
ORDER_LINES = "order-lines"
ORDER_LINE_KEY = "line_id"
PARENT_LINK = "order_id"  # an order line names its order by this field
WAREHOUSE = "warehouse"
LEDGER = "ledger"
WAREHOUSE_LINES = "warehouse-lines"
CRM = "crm"  # the route whose transform adds the customer's name (route-transforms)
CUSTOMERS = "customers"  # the dataset the transforms look up, by its name in the package
CUSTOMER_KEY = "customer_id"
CUSTOMER_NAME_FIELD = "customer_name"  # where the looked-up name travels in a record
ORDERS_FLOW = "orders-out"
UNSPLIT_SLICE = "All"  # the one slice of orders kept unsplit
KILLED_EXIT = 86  # how the warehouse ends its own process

# What the warehouse says when it is down, when it fails a slice.
COULD_NOT_BE_REACHED = "the warehouse could not be reached"
SLICE_FAILED = "the warehouse failed the slice"

# The marker files that make the warehouse misbehave.
DOWN = "down"
REFUSE = "refuse-%s"  # holds the reason
FAIL_SLICE = "fail-slice-%s"  # by the slice's shop and day: fail-slice-12-2026-10-18
CURRENT = "current-%s"
KILL_AFTER_WRITING = "kill-after-writing"
KILL_BEFORE_SECOND_BLOCK = "kill-before-second-block"
TRY_AGAIN_ONCE = "try-again-once"
SLOW_ONCE = "slow-once-%s"  # by key: the first block with it waits while SLOW_WRITING is down
SLOW_WRITING = "slow-writing-%s"  # by key: put down by the warehouse while its slow block waits
POLL_S = 1.0
SLOW_AT_MOST_S = 300  # how long a slow block waits at most, so a scenario that never lets it go still ends
ASKS_TO_TRY_AGAIN = "the warehouse asks to be tried again"

SOURCE_FILE = "source-orders.jsonl"  # the orders a worker's read of the orders returns

IDS_GIVEN = "ids-given.jsonl"  # one line per id the warehouse gave: route, key, id
WRITES = "writes.jsonl"  # one line per change the warehouse wrote (posted or deleted): route, key, op, status

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "The orders of a shop, delivered to a test warehouse: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]

[build-system]
requires = ["uv_build>=0.13.8,<0.14"]
build-backend = "uv_build"
"""

_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_GITIGNORE = "fcon.local.toml\ndist/\n__pycache__/\n"
_INIT = '"""The orders of a shop and the warehouse they go to: written by the acceptance suite."""\n'

# The module's head: its imports, the orders' source file and the warehouse (pages/events_project.py reuses it).
_MODULE_HEAD = '''"""The orders of a shop and their lines, delivered to a test warehouse: version %(version)s.

The warehouse keeps each posting as a JSON file under postings/<route>/ in the scenario's
folder, by the id it gave the posting. Marker files in markers/ make it misbehave: down, refuse
a key, fail a slice, already hold a key, or end its own process after writing a first block or
before writing a second.
"""

import hashlib
import json
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

VERSION = "%(version)s"
FOLDER = Path(%(folder)r)
KILLED_EXIT = %(killed_exit)d
SLOW_AT_MOST_S = %(slow_at_most)d


def _marker(name):
    """The marker file of that name: the scenario put it there to make the warehouse misbehave."""
    return FOLDER / "markers" / name


def _append(name, line):
    """Appends one line to the folder's file `name`, one host at a time: hosts of several slices write at once,
    and appends from two processes can lose a line on Windows. A lock older than 5 s was left by a
    host the scenario killed, and is taken over."""
    lock = FOLDER / (name + ".lock")
    deadline = time.monotonic() + 5
    while True:
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL)
            break
        except (FileExistsError, PermissionError):  # Windows: PermissionError while another host deletes it
            if time.monotonic() > deadline:
                try:
                    lock.unlink(missing_ok=True)
                except PermissionError:  # another host is taking it now
                    pass
            time.sleep(0.005)
    try:
        with (FOLDER / name).open("a", encoding="utf-8") as appended:
            appended.write(line + "\\n")
    finally:
        os.close(handle)
        lock.unlink(missing_ok=True)


def _slice_of(record):
    """A record's shop and day, as the fail-slice marker names them: 12-2026-10-18."""
    return "%%s-%%s" %% (record.get("shop"), str(record.get("ordered_at"))[:10])


class FileSource(MemorySource):
    """The orders the scenario wrote to its folder's %(source_file)s, read afresh at each read."""

    def read(self, ctx, pos, partition=None):
        """Every record of the file, as the memory source reads its own."""
        path = FOLDER / "%(source_file)s"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        self.put(*(json.loads(line) for line in lines if line.strip()))
        ctx.log.info("reading the orders of the source file")
        yield from super().read(ctx, pos, partition)


def _plain(value):
    """A value of a record as JSON keeps it: a decimal or a time as its text."""
    return str(value)


class Warehouse(fc.Destination):
    """A warehouse that posts each record, by the id it gives the posting.

    An idempotency key sent again replaces its posting, so a resend never posts twice; a change
    the hub hands an id for updates that posting. With replaces_slices, a slice's postings are
    replaced by each new delivery of that slice.
    """

    repeat_safe = "idempotency_key"

    def __init__(self, name, replaces_slices=False):
        super().__init__(name)
        self.replaces_slices = replaces_slices
        self._blocks_written = 0

    def _folder(self):
        """This route's postings."""
        folder = FOLDER / "postings" / self.name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _postings(self):
        """Every posting of this route, by its file."""
        return {path: json.loads(path.read_text(encoding="utf-8")) for path in self._folder().glob("W-*.json")}

    def _index(self, kind, name):
        """The index entry of a key or an idempotency key, beside the postings: found without reading them all, so
        a warehouse of a thousand orders writes and deletes as fast as one of three."""
        folder = FOLDER / "index" / self.name / kind
        folder.mkdir(parents=True, exist_ok=True)
        return folder / hashlib.sha256(name.encode("utf-8")).hexdigest()

    def _save(self, dest_id, change, block):
        posting = {"dest_id": dest_id, "key": change.key, "idem_key": change.idem_key,
                   "partition": json.dumps(block.partition.values, sort_keys=True, default=_plain),
                   "record": dict(change.record or {})}
        # Put in place whole: deliveries of other partitions read this folder at the same time.
        whole = self._folder() / (dest_id + ".part")
        whole.write_text(json.dumps(posting, default=_plain), encoding="utf-8")
        whole.replace(self._folder() / (dest_id + ".json"))
        held = self._index("keys", change.key)
        ids = set(json.loads(held.read_text(encoding="utf-8"))) if held.exists() else set()
        held.write_text(json.dumps(sorted(ids | {dest_id})), encoding="utf-8")
        if change.idem_key:
            self._index("idem", change.idem_key).write_text(dest_id, encoding="utf-8")

    def _remove_key(self, key):
        held = self._index("keys", key)
        for dest_id in json.loads(held.read_text(encoding="utf-8")) if held.exists() else []:
            (self._folder() / (dest_id + ".json")).unlink(missing_ok=True)
        held.unlink(missing_ok=True)

    def _replace_slice(self, block):
        """A new delivery of a slice, to a route that replaces whole slices: the slice's postings go."""
        seen = self._folder() / "deliveries.json"
        deliveries = json.loads(seen.read_text(encoding="utf-8")) if seen.exists() else {}
        partition = json.dumps(block.partition.values, sort_keys=True, default=_plain)
        if deliveries.get(partition) != block.delivery_id:
            for path, posting in self._postings().items():
                if posting["partition"] == partition:
                    path.unlink()
            deliveries[partition] = block.delivery_id
            seen.write_text(json.dumps(deliveries), encoding="utf-8")

    def _post(self, change, block):
        """Posts the change: again under its idempotency key, at the id the hub gave, or under a new id."""
        known = change.dest_ids.get(change.change_id)
        sent = self._index("idem", change.idem_key) if change.idem_key else None
        dest_id = sent.read_text(encoding="utf-8") if sent is not None and sent.exists() else None
        if dest_id is not None and not (self._folder() / (dest_id + ".json")).exists():
            dest_id = None  # its posting was removed since
        if dest_id is None and known and (self._folder() / (known + ".json")).exists():
            dest_id = known
        if dest_id is None:
            dest_id = "W-" + uuid.uuid4().hex[:8]
            _append("%(ids_given)s", json.dumps({"route": self.name, "key": change.key, "dest_id": dest_id}))
        self._save(dest_id, change, block)
        return fc.Outcome("applied", dest_id=dest_id)

    def _note_write(self, change):
        """One line per change written, with the record's status, so a scenario can count how many times a key was
        written, and tell in which order its statuses were sent."""
        status = (change.record or {}).get("status")
        _append("%(writes)s", json.dumps({"route": self.name, "key": change.key, "op": change.op, "status": status}))

    def _answer(self, change, block):
        refused = _marker("%(refuse)s" %% change.key)
        if refused.exists():
            return fc.Outcome("refused", reason=refused.read_text(encoding="utf-8"))
        if _marker("%(current)s" %% change.key).exists():
            return fc.Outcome("already_current", dest_id=change.dest_ids.get(change.change_id))
        self._note_write(change)
        if change.op == "delete":
            self._remove_key(change.key)
            return fc.Outcome("applied")
        return self._post(change, block)

    def _slow_once(self, block):
        """The first block with a key whose marker %(slow_once)s is down waits, its write begun, until let go."""
        for change in block.changes:
            if _marker("%(slow_once)s" %% change.key).exists():
                _marker("%(slow_once)s" %% change.key).unlink()
                writing = _marker("%(slow_writing)s" %% change.key)
                writing.write_text("", encoding="utf-8")
                deadline = time.monotonic() + SLOW_AT_MOST_S
                while writing.exists() and time.monotonic() < deadline:
                    time.sleep(0.2)

    def write(self, ctx, block):
        """Posts the block's changes, unless a marker says to try again, to fail, to refuse, or to end the process;
        slow to answer first when a marker says so."""
        self._slow_once(block)
        if _marker("%(try_again)s").exists():
            _marker("%(try_again)s").unlink()
            raise fc.Retry(reason="%(asks_again)s")
        if self._blocks_written and _marker("%(kill_before)s").exists():
            _marker("%(kill_before)s").unlink()
            os._exit(KILLED_EXIT)
        if _marker("%(down)s").exists():
            raise fc.Fail("%(could_not)s: connection refused")
        for change in block.changes:
            if change.record and _marker("%(fail_slice)s" %% _slice_of(change.record)).exists():
                raise fc.Fail("%(slice_failed)s")
        if self.replaces_slices:
            self._replace_slice(block)
        outcomes = fc.Outcomes({change.change_id: self._answer(change, block) for change in block.changes})
        if _marker("%(kill_after)s").exists():
            _marker("%(kill_after)s").unlink()
            os._exit(KILLED_EXIT)
        self._blocks_written += 1
        return outcomes

    def reverse(self, ctx, block):
        """Undoes what the block posted: its keys' postings are removed."""
        for change in block.changes:
            self._remove_key(change.key)
        return fc.Outcomes.all_applied(block)
'''

# The orders read from the source file, and their flow (the deliveries scenarios).
_ORDERS = '''

orders = fc.Dataset(
    "%(orders)s",
    source=FileSource(key="order_id"),
    key="order_id",%(partition)s
    change=fc.Full(),
)
orders_flow = fc.Flow("%(orders_flow)s", orders, to=[%(routes)s])
'''

# The module head with its warehouse, and the orders: what this page object writes.
_MODULE = _MODULE_HEAD + _ORDERS

_ROUTE = 'fc.Route(Warehouse("%(name)s"%(replaces)s), name="%(name)s"%(write_mode)s)'

_LINES = '''
order_lines = fc.Dataset("%(order_lines)s", source=MemorySource(key="%(line_key)s"), key="%(line_key)s", change=fc.Full())
lines_flow = fc.Flow(
    "order-lines-out",
    order_lines,
    to=[fc.Route(Warehouse("%(lines_route)s"), name="%(lines_route)s",
                 parent=fc.ParentRoute(orders, "%(warehouse)s", "%(link)s"))],
)
'''


# The dataset the transforms look up, and the transforms that add the customer's name.
_CUSTOMERS = '''
customers = fc.Dataset("%(customers)s", source=MemorySource(key="%(customer_key)s"), key="%(customer_key)s",
                       change=fc.Full())


def _with_customer_name(change, ctx):
    """The change, its record carrying its customer's name as the dataset "%(customers)s" holds it."""
    if change.op == "delete":
        return change
    customer = ctx.lookup("%(customers)s").get(str(change.record["%(customer_key)s"]))
    return replace(change, record={**change.record, "%(name_field)s": customer["name"]})
'''

_ROUTE_ADDS_NAME = '''

@orders_flow.route("%(crm)s").transform
def crm_with_customer_name(change, ctx):
    """The CRM gets each order with its customer's name."""
    return _with_customer_name(change, ctx)
'''

_READ_ADDS_NAME = '''

@orders.transform
def order_with_customer_name(change, ctx):
    """Each order is kept with its customer's name."""
    return _with_customer_name(change, ctx)
'''

_SPLIT = '''
    partition=[fc.ByValue("shop"), fc.ByDay("ordered_at")],'''


def shop_and_day(name):
    """(shop, day) of a slice's business name: 'Shop 12 · 18 Oct 2026' -> (12, date(2026, 10, 18))."""
    shop, day = name.removeprefix("Shop ").split(" · ")
    return int(shop), day_of(day)


def _route_code(name, replaces_slices=False):
    """The code of one route of the orders: to a warehouse of that name."""
    return _ROUTE % {
        "name": name,
        "replaces": ", replaces_slices=True" if replaces_slices else "",
        "write_mode": ', write_mode="replace_slice"' if replaces_slices else "",
    }


class Posting:
    """One posting the warehouse holds: its id, the record's key, the record."""

    def __init__(self, data):
        self.dest_id = data["dest_id"]
        self.key = data["key"]
        self.record = data["record"]

    def slice(self):
        """The business name of the record's slice: 'Shop 12 · 18 Oct 2026'."""
        return slice_name(int(self.record["shop"]), date.fromisoformat(str(self.record["ordered_at"])[:10]))

    def amount(self):
        return Decimal(str(self.record.get("amount")))

    def __repr__(self):
        return "%s %s %r" % (self.dest_id, self.key, self.record)


class DeliveryProject:
    """The scenario's project, built and recorded, and the warehouse its orders go to."""

    def __init__(self, world, catalog):
        self.world = world
        self.catalog = catalog
        self._parent = None
        self._index = None  # the developer's package index the project locks from, started at its first build
        self.version = None  # (major, minor, patch) recorded last
        self.routes = [WAREHOUSE]  # the routes of the orders, in order
        self.replaces_slices = False
        self.with_lines = False
        self.failed_slice = None  # (shop, day) the warehouse fails every delivery of
        self.split = True  # the orders split by shop and by day; else one slice, "All"
        self.with_customers = False  # the dataset "customers" declared
        self.route_adds_name = False  # the route "crm"'s transform adds the customer's name
        self.read_adds_name = False  # the orders' dataset transform adds the customer's name

    # -- the folders -----------------------------------------------------------

    def _scenario_folder(self):
        if self._parent is None:
            self._parent = Path(tempfile.mkdtemp(prefix="fcon-deliveries-"))
        return self._parent

    @property
    def folder(self):
        """The project's folder: `fcon data deliver` runs on it."""
        return self._scenario_folder() / PACKAGE

    @property
    def warehouse(self):
        """The warehouse's own folder: its postings, its markers and the ids it gave."""
        folder = self._scenario_folder() / "warehouse"
        (folder / "markers").mkdir(parents=True, exist_ok=True)
        return folder

    def close(self):
        if self._index is not None:
            self._index.close()
        if self._parent is not None:
            shutil.rmtree(self._parent, ignore_errors=True)

    # -- names -------------------------------------------------------------------

    @staticmethod
    def full_name(local):
        """A dataset's or route's name in the catalog: 'shop-orders.warehouse'."""
        return "%s.%s" % (PACKAGE, local)

    @property
    def orders_dataset(self):
        return self.full_name(ORDERS)

    @property
    def lines_dataset(self):
        return self.full_name(ORDER_LINES)

    def version_text(self):
        return "%d.%d.%d" % self.version

    # -- writing, building and recording --------------------------------------------

    def _names(self):
        """The names the module's code is written with."""
        return {
            "package": PACKAGE, "version": self.version_text(), "folder": str(self.warehouse),
            "killed_exit": KILLED_EXIT, "orders": ORDERS, "ids_given": IDS_GIVEN, "refuse": REFUSE,
            "current": CURRENT, "kill_before": KILL_BEFORE_SECOND_BLOCK, "kill_after": KILL_AFTER_WRITING,
            "down": DOWN, "could_not": COULD_NOT_BE_REACHED, "fail_slice": FAIL_SLICE, "slice_failed": SLICE_FAILED,
            "routes": ", ".join(_route_code(name, self.replaces_slices and name == WAREHOUSE) for name in self.routes),
            "try_again": TRY_AGAIN_ONCE, "asks_again": ASKS_TO_TRY_AGAIN, "source_file": SOURCE_FILE,
            "partition": _SPLIT if self.split else "", "orders_flow": ORDERS_FLOW, "writes": WRITES,
            "slow_once": SLOW_ONCE, "slow_writing": SLOW_WRITING, "slow_at_most": SLOW_AT_MOST_S,
        }  # fmt: skip

    def _module(self, names):
        """The code of the package's module: the warehouse, the orders and what the scenario added."""
        module = _MODULE % names
        module += self._lookup_code()
        if self.with_lines:
            module += _LINES % {"order_lines": ORDER_LINES, "line_key": ORDER_LINE_KEY, "lines_route": WAREHOUSE_LINES,
                                "warehouse": WAREHOUSE, "link": PARENT_LINK}  # fmt: skip
        return module

    def _write(self):
        """The project's files, written at its current version."""
        names = self._names()
        module = self._module(names)
        code = self.folder / "src" / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (self.folder / ".gitignore").write_text(_GITIGNORE, encoding="utf-8")
        (code / "__init__.py").write_text(_INIT, encoding="utf-8")
        (code / "flows.py").write_text(module, encoding="utf-8")

    def _lookup_code(self):
        """The dataset "customers" and the transforms that look it up, as the scenario declared them."""
        if not self.with_customers:
            return ""
        names = {"customers": CUSTOMERS, "customer_key": CUSTOMER_KEY, "name_field": CUSTOMER_NAME_FIELD, "crm": CRM}
        code = _CUSTOMERS % names
        if self.route_adds_name:
            code += _ROUTE_ADDS_NAME % names
        if self.read_adds_name:
            code += _READ_ADDS_NAME % names
        return code

    def _build(self):
        """`fcon build` in the project's folder, as a developer runs it: the catalog file it wrote.

        The build locks the project's libraries, so the project first locks them from the developer's
        package index (pages/package_index.py), which serves the flow library's placeholder."""
        if self._index is None:
            self._index = DevelopersIndex()
        self._index.lock_from_it(self.folder)
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "fcon", "build"]
        done = subprocess.run(  # noqa: S603 - our own uv, our own command
            command, cwd=str(self.folder), env=stack.fcon_environment({"PYTHONIOENCODING": "utf-8"}),
            capture_output=True, text=True, encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip
        self.world.screen.command("fcon build", done.stdout + done.stderr, done.returncode)
        catalog = self.folder / "dist" / ("%s-%s.catalog.json" % (PACKAGE, self.version_text()))
        if done.returncode != 0 or not catalog.is_file():
            raise AssertionError("`fcon build` did not build %s %s (exit %s):\n%s%s"
                                 % (PACKAGE, self.version_text(), done.returncode, done.stdout, done.stderr))  # fmt: skip
        return json.loads(catalog.read_text(encoding="utf-8"))

    def _record(self):
        """The project written at the next version, built, and recorded in the catalog."""
        self.version = FIRST_VERSION if self.version is None else (self.version[0], self.version[1] + 1, 0)
        self._write()
        result = self.catalog.record(self._build())
        if not result.ended_well():
            raise AssertionError("%s %s was not recorded: %r" % (PACKAGE, self.version_text(), result))

    def give(self, replaces_slices=False, with_lines=False):
        """As setup: the project, its orders going to the warehouse, recorded in the scenario's catalog."""
        self.replaces_slices = replaces_slices
        self.with_lines = with_lines
        self._record()
        self.world.screen.note("%s %s recorded: %s" % (PACKAGE, self.version_text(), ", ".join(self.routes)))

    def give_route_adding_names(self):
        """As setup: the orders, in one slice, going to the route "crm", whose transform adds each order's
        customer name, looked up in the dataset "customers"; recorded."""
        self.routes = [CRM]
        self.split = False
        self.with_customers = self.route_adds_name = True
        self._record()
        self.world.screen.note("%s %s recorded: the route %s adds the customer's name" % (
            PACKAGE, self.version_text(), CRM))  # fmt: skip

    def give_read_adding_names(self):
        """As setup: the orders, in one slice, whose dataset transform adds each order's customer name, looked
        up in the dataset "customers"; recorded."""
        self.split = False
        self.with_customers = self.read_adds_name = True
        self._record()
        self.world.screen.note("%s %s recorded: reading the orders adds the customer's name" % (
            PACKAGE, self.version_text()))  # fmt: skip

    @property
    def customers_dataset(self):
        return self.full_name(CUSTOMERS)

    def source_holds(self, records):
        """The orders a worker's next read of the orders returns."""
        path = self.warehouse / SOURCE_FILE
        path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
        self.world.screen.note("the orders' source holds %r" % (records,))

    def add_lines(self):
        """The order-lines dataset and its route, whose parent is the order on the warehouse, recorded."""
        if not self.with_lines:
            self.with_lines = True
            self._record()

    def add_route(self, name):
        """A new version of the package, sending the orders to one more route, recorded."""
        self.routes.append(name)
        self._record()
        self.world.screen.note("%s %s recorded, with the route %s" % (PACKAGE, self.version_text(), name))

    def install_new_version(self):
        """A new version of the package, the same code but its version, built and recorded."""
        self._record()
        self.world.screen.note("%s %s installed and recorded" % (PACKAGE, self.version_text()))

    # -- the warehouse's markers -------------------------------------------------------

    def _marker(self, name):
        return self.warehouse / "markers" / name

    def _put(self, name, text=""):
        self._marker(name).write_text(text, encoding="utf-8")

    def _take(self, name):
        self._marker(name).unlink(missing_ok=True)

    def down(self):
        self._put(DOWN)
        self.world.screen.note("the warehouse is down")

    def back(self):
        self._take(DOWN)
        self.world.screen.note("the warehouse is back")

    def refuse(self, key, reason):
        self._put(REFUSE % key, reason)
        self.world.screen.note("the warehouse refuses %s: %s" % (key, reason))

    def take(self, key):
        self._take(REFUSE % key)
        self.world.screen.note("the warehouse takes %s now" % key)

    @staticmethod
    def _slice_marker(shop, day):
        return FAIL_SLICE % ("%d-%s" % (shop, day.isoformat()))

    def fail_slice(self, shop, day):
        self.failed_slice = (shop, day)
        self._put(self._slice_marker(shop, day))
        self.world.screen.note("the warehouse fails every delivery of %s" % slice_name(shop, day))

    def take_failed_slice(self):
        """The warehouse takes the slice it failed again."""
        self._take(self._slice_marker(*self.failed_slice))
        self.world.screen.note("the warehouse takes %s again" % slice_name(*self.failed_slice))

    def holds_already(self, key):
        self._put(CURRENT % key)
        self.world.screen.note("the warehouse holds %s already, as it is" % key)

    def asks_to_try_again_once(self):
        """The next block the warehouse is given asks to be tried again (a `Retry`), once."""
        self._put(TRY_AGAIN_ONCE)
        self.world.screen.note("the warehouse asks to be tried again, once")

    def asked_to_try_again(self):
        """Whether the warehouse has asked to be tried again since it was told to."""
        return not self._marker(TRY_AGAIN_ONCE).exists()

    def slow_once(self, key):
        """From now on the warehouse is slow to answer the first block with that key: it waits until let go."""
        self._put(SLOW_ONCE % key)
        self.world.screen.note("the warehouse will be slow to answer for %s" % key)

    def slow_write_begun_within(self, key, within_s):
        """Why the warehouse's slow block with that key had not begun within_s, if it had not."""
        deadline = time.monotonic() + within_s
        while not self._marker(SLOW_WRITING % key).exists():
            if time.monotonic() > deadline:
                return "the warehouse was not sent %s within %d s" % (key, within_s)
            time.sleep(POLL_S)
        return None

    def let_slow_write_go(self, key):
        self._take(SLOW_WRITING % key)
        self.world.screen.note("the warehouse answers for %s at last" % key)

    def kill_after_writing(self):
        self._put(KILL_AFTER_WRITING)

    def kill_before_second_block(self):
        self._put(KILL_BEFORE_SECOND_BLOCK)

    # -- what the warehouse holds ---------------------------------------------------------

    def postings(self, route=WAREHOUSE):
        """Every posting the warehouse holds on that route."""
        folder = self.warehouse / "postings" / route
        if not folder.is_dir():
            return []
        return [Posting(json.loads(path.read_text(encoding="utf-8"))) for path in sorted(folder.glob("W-*.json"))]

    def keys_held(self, route=WAREHOUSE):
        """The keys of the postings on that route, sorted, one per posting."""
        return sorted(posting.key for posting in self.postings(route))

    def postings_of(self, key, route=WAREHOUSE):
        return [posting for posting in self.postings(route) if posting.key == str(key)]

    def keys_in_slice(self, name, route=WAREHOUSE):
        return sorted(posting.key for posting in self.postings(route) if posting.slice() == name)

    def first_id_given(self, key, route=WAREHOUSE):
        """The first id the warehouse gave that key on that route, or None."""
        path = self.warehouse / IDS_GIVEN
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        given = [json.loads(line) for line in lines if line.strip()]
        return next((each["dest_id"] for each in given if each["route"] == route and each["key"] == str(key)), None)

    def writes_of(self, key, route=WAREHOUSE):
        """How many times the warehouse wrote that key on that route (posted or deleted)."""
        path = self.warehouse / WRITES
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        written = [json.loads(line) for line in lines if line.strip()]
        return sum(1 for each in written if each["route"] == route and each["key"] == str(key))

    def customer_names_sent(self, key, route=CRM):
        """The customer name of each posting of that key on that route, None where it has none."""
        return [posting.record.get(CUSTOMER_NAME_FIELD) for posting in self.postings_of(key, route)]

    def received_customer_name(self, route, key, name):
        """Why the route does not hold the order once, with that customer name, if it does not."""
        names = self.customer_names_sent(key, route)
        if names == [name]:
            return None
        return "expected %s to hold order %s once, with the customer name %r; it holds %r" % (
            route, key, name, self.postings_of(key, route))  # fmt: skip

    def is_recorded(self):
        """Whether the scenario's project has been recorded: its steps run on the real engine."""
        return self.version is not None
