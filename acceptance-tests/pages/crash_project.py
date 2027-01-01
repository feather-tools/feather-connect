"""The crash scenarios' package "crash-flows": what is read from the shop outside and sent to the warehouse outside.

Both are the small web program of scripts/outside_systems.py, which the scenario runs and nothing kills
(fault-tests, design decision 2). The package declares:

- "orders": named by the shop's signed webhook, fetched by key, and listed whole by its comparison; sent to
  the route "warehouse" through a transform the scenario can hold.
- "polled-orders": the same shop's orders, read by a scheduled poll of what changed since the last one; sent to
  the same warehouse by the route "warehouse-by-poll".
- "prices": the shop's prices, named by its webhook; sent to the route "tills", which holds a price that moves
  by more than half until someone approves it.

Each worker hosts a copy of the package's folder with its own name in a file. The package writes that name down
before it asks a system outside, or while its transform is held, so the scenario knows which worker to kill.

The package's names, its code and those notes live here.
"""

import shutil
import tempfile
from pathlib import Path

PACKAGE = "crash-flows"
MODULE = "crash_flows"
VERSION = "1.0"
WEBHOOK_CONNECTION = "shop-orders"
ORDERS, POLLED, PRICES = "orders", "polled-orders", "prices"
ORDERS_FLOW, POLLED_FLOW, PRICES_FLOW = "orders-out", "polled-orders-out", "prices-out"
WAREHOUSE, BY_POLL, TILLS = "warehouse", "warehouse-by-poll", "tills"
SECRET_OF = {WAREHOUSE: "orders_webhook", TILLS: "prices_webhook"}  # each dataset's webhook has a secret of its own
DATASET_OF = {WAREHOUSE: ORDERS, TILLS: PRICES}  # the dataset whose events a route's flow follows
FLOW_OF = {WAREHOUSE: ORDERS_FLOW, TILLS: PRICES_FLOW}

TRANSFORM = "transform"  # what the note says a worker is doing, beside the kinds of requests
WORKER_FILE = "worker.txt"  # in a worker's copy of the folder: its name
HOLD_FILE = "hold-transform"  # in the notes' folder: the transform waits while it is there

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "The crash scenarios' package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]
"""

_FCON_TOML = "contract = 1\n"

_CODE = '''"""The shop's orders and prices, sent to its warehouse and its tills: the crash scenarios' package."""

import json
import time
import urllib.request
from pathlib import Path

import fcon_sdk as fc

URL = %(url)r
NOTES = Path(%(notes)r)
WORKER = Path(__file__).parents[2] / "%(worker_file)s"
HOLD = NOTES / "%(hold_file)s"


def note(doing):
    """Writes down which worker does this now."""
    if WORKER.exists():
        (NOTES / doing).write_text(WORKER.read_text(encoding="utf-8"), encoding="utf-8")


def ask(path, **asked):
    """One question to a system outside, as JSON; an answer that never comes is a passing error."""
    note(path.rsplit("/", 1)[1])
    request = urllib.request.Request(URL + path, data=json.dumps(asked, default=str).encode())
    try:
        with urllib.request.urlopen(request, timeout=300) as answer:
            return json.loads(answer.read())
    except (OSError, ValueError) as err:
        raise fc.Retry(reason="no answer: " + type(err).__name__)


def paged(kind, after, place):
    """Every page of the shop's list, or of its changes, past `after`."""
    while True:
        page = ask("/shop/" + kind, after=after)
        yield page["orders"], page["last"]
        if page["last"]:
            return
        after = page["orders"][-1][place]


class Shop(fc.Source):
    """The shop: its webhook names what changed; it is asked for each by its key, or lists all it has."""

    connection = "%(connection)s"

    def list_all(self, ctx):
        """Everything the shop has, a page a block."""
        for orders, last in paged("list", 0, "id"):
            yield fc.Block(orders, last=last)

    def fetch(self, ctx, keys):
        """What the shop has now of each key, and which of them it no longer has."""
        found = {str(each["id"]): each for each in ask("/shop/fetch", keys=list(keys))}
        yield fc.Block(list(found.values()), deletes=[fc.Deleted(key) for key in keys if key not in found], last=True)


class ChangedInShop(fc.Source):
    """What changed in the shop since the last read, by the number the shop gives each change."""

    def read(self, ctx, pos, partition=None):
        """The changes past the position, a page a block."""
        for orders, last in paged("changes", pos or 0, "version"):
            yield fc.Block(orders, cursor=orders[-1]["version"] if orders else pos, last=last)


class Warehouse(fc.Destination):
    """A route of the warehouse outside, which updates its records by key."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        """Sends the block's changes in one request."""
        changes = [{"change_id": each.change_id, "idem_key": each.idem_key, "op": each.op, "key": each.key,
                    "record": each.record and dict(each.record)} for each in block.changes]
        said = ask("/warehouse/" + self.name + "/write", changes=changes)
        words = {"applied": "applied", "repeat": "already_current"}
        return fc.Outcomes({each: fc.Outcome(words[answer], dest_id=each) for each, answer in said.items()})



def by_webhook(secret):
    """Named by the shop's webhook, signed with that secret of the connection."""
    return fc.Events(secret=fc.Secret(secret), signature="hmac-sha256")


orders = fc.Dataset("%(orders)s", source=Shop(), key="id", change=by_webhook("%(orders_secret)s"),
                    partition=fc.ByKeyHash(%(slices)d))
orders_out = fc.Flow("%(orders_flow)s", orders, to=[fc.Route(Warehouse("%(warehouse)s"), name="%(warehouse)s")],
                     schedule="0 2 * * *")


@orders_out.route("%(warehouse)s").transform
def in_the_warehouses_form(change, ctx):
    """The order as the warehouse wants it; waits while the scenario holds it."""
    if HOLD.exists():
        note("%(transform)s")
        while HOLD.exists():
            time.sleep(0.1)
    return change


polled = fc.Dataset("%(polled)s", source=ChangedInShop(), key="id", change=fc.Cursor("version"))
polled_out = fc.Flow("%(polled_flow)s", polled, to=[fc.Route(Warehouse("%(warehouse)s"), name="%(by_poll)s")])

prices = fc.Dataset("%(prices)s", source=Shop(), key="id", change=by_webhook("%(prices_secret)s"))
prices_out = fc.Flow("%(prices_flow)s", prices, to=[fc.Route(
    Warehouse("%(tills)s"), name="%(tills)s", approval=fc.Approval(rules={"price-moves": "price change > 50%%"}))])
'''


class CrashProject:
    """The package's folder, a copy of it for each worker, and what the package wrote down."""

    def __init__(self):
        self.deliveries = None  # pages/delivery_commands.py on this project, set by pages/crashes.py
        self._parent = Path(tempfile.mkdtemp(prefix="fcon-crashes-"))
        self._notes = self._parent / "notes"
        self._notes.mkdir()
        self.folder = self._parent / PACKAGE

    @staticmethod
    def full_name(local):
        """An entry's name in the catalog: "warehouse" -> "crash-flows.warehouse"."""
        return "%s.%s" % (PACKAGE, local)

    def write(self, url, slices):
        """The package's folder: its orders in that many slices, the shop and the warehouse at that address."""
        names = {
            "package": PACKAGE, "version": VERSION, "url": url, "notes": str(self._notes), "slices": slices,
            "worker_file": WORKER_FILE, "hold_file": HOLD_FILE, "connection": WEBHOOK_CONNECTION,
            "orders_secret": SECRET_OF[WAREHOUSE], "prices_secret": SECRET_OF[TILLS], "orders": ORDERS, "polled": POLLED, "prices": PRICES,
            "orders_flow": ORDERS_FLOW, "polled_flow": POLLED_FLOW, "prices_flow": PRICES_FLOW,
            "warehouse": WAREHOUSE, "by_poll": BY_POLL, "tills": TILLS, "transform": TRANSFORM,
        }  # fmt: skip
        code = self.folder / "src" / MODULE
        code.mkdir(parents=True)
        (self.folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_CODE % names, encoding="utf-8")

    def copy_for(self, worker):
        """A copy of the folder that carries the worker's name."""
        copy = self._parent / worker
        shutil.copytree(self.folder, copy, ignore=shutil.ignore_patterns("__pycache__"))
        (copy / WORKER_FILE).write_text(worker, encoding="utf-8")
        return copy

    def hold_transform(self):
        """The warehouse's transform waits from now on, until let_transform_go."""
        (self._notes / HOLD_FILE).write_text("", encoding="utf-8")

    def let_transform_go(self):
        """The transform goes on."""
        (self._notes / HOLD_FILE).unlink()

    def last_doing(self, what):
        """The name of the worker whose package last did this, or None."""
        note = self._notes / what
        return note.read_text(encoding="utf-8") if note.exists() else None

    def close(self):
        """Removes the folders."""
        shutil.rmtree(self._parent, ignore_errors=True)
