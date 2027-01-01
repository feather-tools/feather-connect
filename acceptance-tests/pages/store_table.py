"""A flow package with a table of stores (`fc.Slices`, #94): the flow-library,
running-work and deliveries scenarios of the slice table.

The package "store-flows" (module `store_flows`) is written by this page object
into the workers' scenario folder (pages/workers.py), laid out as `fcon new`
lays one out. Its table lists the stores the words name; by default three,
"store-01" and "store-03" on source system A and "store-02" on source system
B, each with its own price destination on its system. The dataset "sales"
(key `sale_id`) is read from the table by the flow "store-sales"; the dataset
"prices" (key `sku`) is sent by the flow "store-prices" to the table under the
route name "store-pos", one route per store.

Each store's source reads the sales of a JSON file of the scenario's folder
(`sales/<store>.json`), each sale naming the system that read it; each store's
price destination writes what it gets to `received/<store>/<key>.json`, or,
while a marker file `down/<store>` exists, asks to be tried again (`Retry`):
the store's system is down.

The package's definitions are written by the flow library from that code
(`fcon_sdk.write_catalog`) and recorded with `fcon catalog record`; a refusal
of the flow library is read back as `{"ok": false, "error": {...}}`. A run by
hand is queued through support/engine_work.py (`queue-run`); the schedule's
past starts of each store, as an earlier leader would have written them,
through `past-slice-start`; what each run, version and delivery became is read
from the scenario's database.

The package's names, its code, every text and query the steps rely on live here.
"""

import json
import time
from datetime import UTC, datetime, timedelta

from pages.scheduling import SWITCH, ON
from pages.workers import POLL_S, RUN_ENDS_WITHIN_S, DELIVERED_WITHIN_S

PACKAGE = "store-flows"
MODULE = "store_flows"
VERSION = "1.0"
FIELD = "store"  # the table's field: each record's slice
STORES = ("store-01", "store-02", "store-03")
SYSTEMS = {"store-01": "A", "store-02": "B", "store-03": "A"}  # the source system of each store
SALES, PRICES = "sales", "prices"
SALES_FLOW, PRICES_FLOW = "store-sales", "store-prices"
FAN_OUT = "store-pos"  # the route name the prices flow fans out under: "store-pos-store-01", ...
SALES_PER_STORE = 2
PRICE_COUNT = 3
SYSTEM_FIELD = "system"  # each sale names the source system that read it
DOWN_FOLDER, SALES_FOLDER, RECEIVED_FOLDER = "down", "sales", "received"
NO_SOURCE = "no source"  # what a refusal of a row without a source says, with the row's name

APPLIED, FAILED = "applied", "failed"
RETRIED = "retried"  # a delivery attempt's state after a passing error: to be tried again
SUCCEEDED = "succeeded"
RUN_ENDED = ("succeeded", "failed", "cancelled", "skipped")
SCHEDULE_WAIT_S = 4 * 60  # the server's start, its first ticks, and each store's run

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A test package of the acceptance suite: a table of stores."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]
"""

_MODULE_HEAD = '''"""The stores of the test package %(package)s: their sales, read per store, and prices sent to each.

Each store's source reads sales/<store>.json in the scenario's folder; each store's price
destination writes received/<store>/<key>.json, or asks to be tried again while down/<store>
exists: that store's system is down.
"""

import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

FOLDER = Path(%(folder)r)


class PosSource(fc.Source):
    """A store's sales on a point-of-sale system, each naming the system that read it."""

    system = ""

    def __init__(self, store):
        self.store = store

    def read(self, ctx, pos, partition=None):
        """Every sale of the store's file, in one block."""
        path = FOLDER / "%(sales)s" / (self.store + ".json")
        sales = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        yield fc.Block([{**sale, "%(system_field)s": self.system} for sale in sales], last=True)


class PosA(PosSource):
    """Source system A."""

    system = "A"


class PosB(PosSource):
    """Source system B."""

    system = "B"


class PosPrices(fc.Destination):
    """A store's prices on its own system: written to received/<store>/, unless that system is down."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, system, store):
        super().__init__("pos-%%s-prices-%%s" %% (system.lower(), store))
        self.store = store

    def write(self, ctx, block):
        """Writes each price to its file, or asks to be tried again while the store's system is down."""
        if (FOLDER / "%(down)s" / self.store).exists():
            raise fc.Retry(reason="the system of %%s could not be reached" %% self.store)
        folder = FOLDER / "%(received)s" / self.store
        folder.mkdir(parents=True, exist_ok=True)
        for change in block.changes:
            path = folder / (str(change.key) + ".json")
            if change.op == "delete":
                path.unlink(missing_ok=True)
            else:
                path.write_text(json.dumps(dict(change.record or {}), default=str), encoding="utf-8")
        return fc.Outcomes.all_applied(block)


stores = fc.Slices("%(field)s", [
%(rows)s])
'''

_ROW = '    fc.Slice("%(store)s"%(source)s%(destination)s%(schedule)s),\n'

_SALES = '''%(labelled)s
sales = fc.Dataset("%(sales)s", source=stores, key="sale_id", change=fc.Full()%(labels)s)
sales_flow = fc.Flow("%(sales_flow)s", sales, to=[MemoryDestination("sales-archive")])
'''

# The label each store's slice is shown by, from the flow's code (`partition_labels`).
_LABELLED = '''
LABELS = %(names)r


def labelled(values):
    """Each store's slice under the name the code gives it."""
    return {"%(field)s": LABELS[values["%(field)s"]]}
'''

_PRICES = '''
prices = fc.Dataset("%(prices)s", source=MemorySource(%(price_records)r, key="sku"), key="sku", change=fc.Full())
prices_flow = fc.Flow("%(prices_flow)s", prices, to=[fc.Route(stores, name="%(fan_out)s")])
'''

# Writes the definitions file from the code, or prints the flow library's refusal.
_DEFINITIONS_SCRIPT = """
import json, sys
import fcon_sdk as fc

try:
    fc.write_catalog(sys.argv[1], fc.import_declarations(sys.argv[2]), package=sys.argv[3], version=sys.argv[4])
except fc.FlowCodeError as err:
    print(json.dumps({"ok": False, "error": {"code": err.code, "where": err.where, "message": err.message,
                                             "fix": err.fix}}))
    sys.exit(1)
print(json.dumps({"ok": True}))
"""

_RUNS_OF_FLOW = """
    SELECT run.id, run.state, run.scheduled_at, run.slice FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(name)s AND run.started_by = 'schedule' AND run.skip_reason IS NULL
    ORDER BY run.scheduled_at
"""

_SLICE_VERSIONS = """
    SELECT part."values" ->> %(field)s, version.number, version.added FROM fcon.version AS version
    JOIN fcon.partition AS part ON part.tenant_id = version.tenant_id AND part.id = version.partition_id
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE dataset.name = %(name)s AND dataset.kind = 'dataset' AND version.state = 'sealed'
    ORDER BY 1, version.number
"""

# The label each slice of the dataset is shown by, by its store.
_SLICE_LABELS = """
    SELECT part."values" ->> %(field)s, part.labels ->> %(field)s FROM fcon.partition AS part
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = part.tenant_id AND dataset.id = part.dataset_id
    WHERE dataset.name = %(name)s AND dataset.kind = 'dataset'
    ORDER BY 1
"""

_ROUTE_DELIVERIES = """
    SELECT delivery.id, version.number, delivery.state, (
        SELECT string_agg(attempt.state || ': ' || coalesce(attempt.error_message, ''), ' | '
                          ORDER BY attempt.number)
        FROM fcon.delivery_attempt AS attempt
        WHERE attempt.tenant_id = delivery.tenant_id AND attempt.delivery_id = delivery.id
    ) AS attempts
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    LEFT JOIN fcon.version AS version ON version.tenant_id = delivery.tenant_id AND version.id = delivery.version_id
    WHERE route.name = %(name)s AND delivery.kind <> 'starting'
    ORDER BY delivery.created_at
"""

# "The system is back": the wait before the delivery's next try, skipped.
_TRY_NOW = """
    UPDATE fcon.task AS task SET not_before = statement_timestamp()
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE task.tenant_id = delivery.tenant_id AND task.delivery_id = delivery.id
        AND route.name = %(name)s AND task.state = 'queued'
"""


def full_name(local):
    """A catalog entry's name in full: "sales" -> "store-flows.sales"."""
    return "%s.%s" % (PACKAGE, local)


def fanned_route(store, route=FAN_OUT):
    """The route the fan-out makes for a store: "store-01" -> "store-pos-store-01"."""
    return "%s-%s" % (route, store)


def sale_ids(store):
    """The keys of the sales a store's source holds."""
    return ["%s-sale-%d" % (store, number) for number in range(1, SALES_PER_STORE + 1)]


class StoreTable:
    """The scenario's package with a table of stores, its runs, its slices and its deliveries."""

    def __init__(self, world, catalog, workers, scheduling):
        self.world = world
        self.catalog = catalog
        self.workers = workers
        self.scheduling = scheduling
        self.stores = list(STORES)
        self.systems = dict(SYSTEMS)
        self.without_source = set()
        self.schedules = {}  # store -> its row's schedule
        self.has_sales = False
        self.labels = {}  # store -> the label the code gives its slice
        self.has_prices = False
        self.fan_out = FAN_OUT
        self.sales_held = 0
        self.folder = None
        self.result = None  # the latest writing of the definitions: {"ok": ...}
        self.definitions = None
        self.expected_starts = {}  # store -> the scheduled time its run is expected at

    # -- the package's code ----------------------------------------------------

    def table(self, *stores, without_source=()):
        self.stores = list(stores)
        self.without_source = set(without_source)

    def reads_sales(self):
        self.has_sales = True

    def labelled(self, labels):
        """The code labels each store's slice: {store: label}."""
        self.labels = dict(labels)

    def sends_prices(self, route=FAN_OUT):
        self.has_prices = True
        self.fan_out = route

    def scheduled_at(self, minutes):
        """Each store's row on the schedule at its minute past each hour."""
        self.schedules = {store: "%d * * * *" % minute for store, minute in zip(self.stores, minutes, strict=True)}

    def on_systems(self, systems):
        self.systems = dict(systems)

    def holds_sales(self, count):
        """Each store's source holds `count` sales."""
        self.sales_held = count
        root = self._root()
        (root / SALES_FOLDER).mkdir(parents=True, exist_ok=True)
        for store in self.stores:
            sales = [{"sale_id": key, "amount": "10.00"} for key in sale_ids(store)[:count]]
            (root / SALES_FOLDER / (store + ".json")).write_text(json.dumps(sales), encoding="utf-8")

    def _root(self):
        """The package's folder, in the workers' scenario folder."""
        if self.folder is None:
            self.folder = self.workers._scenario_folder() / ("%s-%s" % (PACKAGE, VERSION))  # noqa: SLF001
            self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder

    def _row(self, store):
        system = self.systems.get(store, "A")
        source = "" if store in self.without_source else ", source=Pos%s(%r)" % (system, store)
        destination = ", destination=PosPrices(%r, %r)" % (system, store) if self.has_prices else ""
        schedule = ", schedule=%r" % self.schedules[store] if store in self.schedules else ""
        return _ROW % {"store": store, "source": source, "destination": destination, "schedule": schedule}

    def write_package(self):
        """The package's folder with its code, as the words have described it."""
        root = self._root()
        names = {"package": PACKAGE, "version": VERSION, "folder": str(root), "sales": SALES_FOLDER,
                 "down": DOWN_FOLDER, "received": RECEIVED_FOLDER, "system_field": SYSTEM_FIELD, "field": FIELD,
                 "rows": "".join(self._row(store) for store in self.stores), "sales_flow": SALES_FLOW,
                 "prices": PRICES, "prices_flow": PRICES_FLOW, "fan_out": self.fan_out,
                 "price_records": [{"sku": "sku-%d" % n, "price": "%d.00" % n} for n in range(1, PRICE_COUNT + 1)]}
        module = _MODULE_HEAD % names
        if self.has_sales:
            labelled = _LABELLED % {"names": self.labels, "field": FIELD} if self.labels else ""
            module += _SALES % {**names, "sales": SALES, "labelled": labelled,
                                "labels": ", partition_labels=labelled" if self.labels else ""}  # fmt: skip
        if self.has_prices:
            module += _PRICES % names
        code = root / "src" / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (root / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (root / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
        (code / "__init__.py").write_text('"""The test package %s."""\n' % PACKAGE, encoding="utf-8")
        (code / "stores.py").write_text(module, encoding="utf-8")
        self.workers.folders[(PACKAGE, VERSION)] = root
        self.workers.latest[PACKAGE] = VERSION
        return root

    # -- recording it ------------------------------------------------------------

    def record(self):
        """The definitions written by the flow library from the code and, unless it refused, recorded."""
        root = self.write_package()
        path = root.parent / ("%s-%s.definitions.json" % (PACKAGE, VERSION))
        script = root.parent / "write_store_definitions.py"
        script.write_text(_DEFINITIONS_SCRIPT, encoding="utf-8")
        done = self.workers._workspace_python(script, [str(path), MODULE, PACKAGE, VERSION],  # noqa: SLF001
                                              {"PYTHONPATH": str(root / "src")})  # fmt: skip
        self.world.screen.note("the flow library writes the definitions of %s %s" % (PACKAGE, VERSION))
        try:
            self.result = json.loads(done.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            self.result = {"ok": False, "crashed": done.stdout + done.stderr}
        if not self.result.get("ok"):
            return
        self.definitions = json.loads(path.read_text(encoding="utf-8"))
        recorded = self.catalog.record(self.definitions)
        if not recorded.ended_well():
            self.result = {"ok": False, "recorded": repr(recorded)}

    def recorded(self):
        """Why the package was not recorded, if it was not."""
        return None if self.result and self.result.get("ok") else "the package was not recorded: %r" % (self.result,)

    def _item(self, kind, local):
        """The definitions' item of that kind (`datasets`, `flows`, ...) named `local`, in full or not."""
        for item in self.definitions.get(kind, []):
            if item.get("name") in (local, full_name(local)):
                return item
        raise AssertionError("no %s %s in the definitions: %r" % (kind, local, self.definitions))

    def dataset_slices(self, dataset):
        """The names of the slices the definitions list for the dataset, in order."""
        table = self._item("datasets", dataset).get("slices") or {}
        return [row.get("name") for row in table.get("rows", [])] if isinstance(table, dict) else table

    def lists_slices(self, dataset, stores):
        """Why the dataset does not list exactly those slices, if it does not."""
        problem = self.recorded()
        if problem is not None:
            return problem
        listed = self.dataset_slices(dataset)
        return None if listed == list(stores) else "the dataset %s lists the slices %r, not %r: %r" % (
            dataset, listed, list(stores), self._item("datasets", dataset))  # fmt: skip

    def has_routes(self, flow, routes):
        """Why the catalog does not list each route of the flow, and only those, if it does not."""
        problem = self.recorded()
        if problem is not None:
            return problem
        missing = [route for route in routes if not self.catalog.lists_name(full_name(route))[0]]
        return "the catalog does not list the routes %r of %s:\n%s" % (
            missing, flow, self.catalog.lists_name(full_name(flow))[1]) if missing else None  # fmt: skip

    def refused_no_source(self, store):
        """Why the recording was not refused, saying the store has no source to read through, if it was not."""
        error = (self.result or {}).get("error")
        if not error:
            return "expected the flow library to refuse the table: %r" % (self.result,)
        said = "%s %s" % (error.get("message", ""), error.get("fix", ""))
        missing = [text for text in (store, NO_SOURCE) if text not in said]
        return "the refusal does not say %r: %r" % (missing, error) if missing else None

    # -- a worker and runs -------------------------------------------------------

    def worker_running(self):
        """The package recorded and a worker for it running, listed."""
        self.record()
        problem = self.recorded()
        if problem is not None:
            return problem
        return self.workers.running((PACKAGE, VERSION))

    def start_run(self, flow):
        """A run of the flow, started by hand, with its plan task: the run's id."""
        asked = {"package": PACKAGE, "flow": flow, "version": VERSION}
        run_id = self.workers.engine_work("queue-run", asked)["run_id"]
        self.workers.runs.append((flow, run_id))
        self.world.screen.note("the operator starts a run of %s (run %s)" % (full_name(flow), run_id))
        return run_id

    def slice_records(self, dataset):
        """The records of each slice's sealed versions, by the slice's store."""
        asked = {"package": PACKAGE, "dataset": dataset, "field": FIELD}
        return self.workers.engine_work("sealed-by-slice", asked)["slices"]

    def holds_own_sales(self, dataset):
        """Why each store's slice does not hold the sales of its own source, and only those, if it does not."""
        held = self.slice_records(dataset)
        wrong = {}
        for store in self.stores:
            records = held.get(store, [])
            got = sorted((record.get("sale_id"), record.get(SYSTEM_FIELD), record.get(FIELD)) for record in records)
            expected = sorted((key, self.systems[store], store) for key in sale_ids(store)[: self.sales_held])
            if got != expected:
                wrong[store] = (got, expected)
        return "slices whose records are not their own source's, (got, expected): %r" % wrong if wrong else None

    # -- the schedule ------------------------------------------------------------

    def hour_passes(self):
        """The flow switched on; each store's last start an hour before its latest time on the schedule, recorded
        as an earlier leader would have; then the server scheduling: each store's latest time is due at once."""
        result = self.catalog.set(full_name(SALES_FLOW), SWITCH, ON)
        if not result.ended_well():
            raise AssertionError("the flow %s was not switched on: %r" % (SALES_FLOW, result))
        now = datetime.now(UTC)
        for store, schedule in self.schedules.items():
            minute = int(schedule.split()[0])
            latest = now.replace(minute=minute, second=0, microsecond=0)
            if latest > now:
                latest -= timedelta(hours=1)
            self.expected_starts[store] = latest
            asked = {"package": PACKAGE, "flow": SALES_FLOW, "slice": {FIELD: store},
                     "scheduled_at": (latest - timedelta(hours=1)).isoformat(), "reason": "flow switched off"}
            self.workers.engine_work("past-slice-start", asked)
            self.world.screen.note("%s last started on its schedule at %s" % (store, latest - timedelta(hours=1)))
        self.scheduling.scheduling()

    def _scheduled_runs(self):
        return self.workers._select(_RUNS_OF_FLOW, name=full_name(SALES_FLOW))  # noqa: SLF001

    def runs_at_store_times(self):
        """Why a run per store, at its store's time, did not succeed within SCHEDULE_WAIT_S, if one did not."""
        deadline = time.monotonic() + SCHEDULE_WAIT_S
        while True:
            runs = self._scheduled_runs()
            found = {}
            for _id, state, scheduled_at, slice_values in runs:
                store = (slice_values or {}).get(FIELD)
                if store in self.expected_starts and scheduled_at == self.expected_starts[store]:
                    found.setdefault(store, []).append(state)
            ended = all(len(found.get(store, [])) == 1 and found[store][0] in RUN_ENDED for store in self.expected_starts)
            if ended or time.monotonic() > deadline:
                break
            time.sleep(POLL_S)
        wrong = {store: found.get(store) for store in self.expected_starts if found.get(store) != [SUCCEEDED]}
        if not wrong:
            return None
        return "the runs of each store at its time, (store: states): %r; expected at %r; every run by the " \
               "schedule: %r\nthe worker printed:\n%s" % (wrong, self.expected_starts, runs, self.workers.output())

    def slice_versions(self, dataset, number, added):
        """Why each store's slice of the dataset has not that sealed version with that many added, if not."""
        rows = self.workers._select(_SLICE_VERSIONS, field=FIELD, name=full_name(dataset))  # noqa: SLF001
        missing = [store for store in self.stores if (store, number, added) not in rows]
        return "slices without version %d of %d added: %r; sealed (store, number, added): %r" % (
            number, added, missing, rows) if missing else None  # fmt: skip

    def shows_slices_as(self, dataset, labels):
        """Why the dataset's slices are not shown by these labels, in the stores' order, if they are not."""
        rows = self.workers._select(_SLICE_LABELS, field=FIELD, name=full_name(dataset))  # noqa: SLF001
        shown = [label for _, label in rows]
        return None if shown == list(labels) else "the slices (store, label) are %r, not %r" % (rows, list(labels))

    # -- the stores' systems and the deliveries ---------------------------------------

    def down(self, store):
        (self._root() / DOWN_FOLDER).mkdir(parents=True, exist_ok=True)
        (self._root() / DOWN_FOLDER / store).write_text("down", encoding="utf-8")
        self.world.screen.note("the system of %s is down" % store)

    def back(self, store):
        (self._root() / DOWN_FOLDER / store).unlink(missing_ok=True)
        self.workers._select(_TRY_NOW + " RETURNING task.id", name=full_name(fanned_route(store)))  # noqa: SLF001
        self.world.screen.note("the system of %s is back (the delivery's wait skipped)" % store)

    def deliveries(self, route):
        rows = self.workers._select(_ROUTE_DELIVERIES, name=full_name(route))  # noqa: SLF001
        return [dict(zip(("id", "version", "state", "attempts"), row, strict=True)) for row in rows]

    def _until(self, found, timeout_s=DELIVERED_WITHIN_S):
        """Waits for found() within the run's end and timeout_s after; True when it came."""
        if self.workers.runs:
            self.workers._run_ended(self.workers.last_run())  # noqa: SLF001
        deadline = time.monotonic() + timeout_s
        while not found():
            if time.monotonic() > deadline:
                return False
            if self.workers.process is not None and self.workers.process.poll() is not None:
                return found()
            time.sleep(POLL_S)
        return True

    def applied(self, *routes):
        """Why the delivery of the version to each route is not applied, if it is not."""
        def all_applied():
            return all(any(each["state"] == APPLIED for each in self.deliveries(route)) for route in routes)

        if self._until(all_applied):
            return None
        return "not every delivery applied: %r; %s" % (
            {route: self.deliveries(route) for route in routes}, self.workers._run_shown(self.workers.last_run()))  # noqa: SLF001

    def failed_to_try_again(self, route):
        """Why the delivery to the route is not failed with a passing error, to be tried again, if it is not."""
        def retried():
            return any(each["state"] != APPLIED and RETRIED in (each["attempts"] or "")
                       for each in self.deliveries(route))  # fmt: skip

        if self._until(retried, RUN_ENDS_WITHIN_S):
            return None
        return "the delivery to %s was not failed, to be tried again: %r" % (route, self.deliveries(route))
