"""The Postgres-connector scenarios' project: the flow package "shop-flows", which reads the shop's
database (pages/shop_database.py) and writes back into it through the built-in Postgres connector
package, installed, recorded, run, delivered and reversed.

It builds on the connector-packages scenarios' project (pages/connector_project.py) for what
any flow package binding a connector package needs: the package installed into the flow
package's `src` with `uv pip install --target` (here the workspace's own
`packages/connectors/fcon-connector-postgres`), the definitions written by the flow library and
recorded with `fcon catalog record`, and runs on a worker for the flow package's folder. The
till's own methods are not used here.

What the developer declares follows the scenario's words: the dataset "orders" reading the
table `orders` (by its change column with a look-back, or whole), or sliced by store as a table of
slices whose rows each read their store's orders by a query (the hub plans no dataset split by a
value it reads itself: "read it from a table"), the dataset
"paid-orders" reading the query of the paid orders; a flow reading a dataset into memory, or the
flow "orders-out" sending the orders to the route "order-copy" (upsert or replace a slice, its
deletes as the words choose) or the route "order-log" (append), each through the connection
"shop-db". Once recorded, the connection's sides are set as an operator sets them
(`fcon connections set shop-db read.host ...`, the password with `set-secret`) to the shop
database's read user and write user, TLS turned off unless the scenario says otherwise: the
database offers none.

A delivery is waited for as the worker makes it after a run; a reverse is asked for with
`fcon data reverse <delivery> --reason <text>` and made by the worker. The deliveries, their
attempts and the reads' counts are read from the scenario's database. Every name, code text and
phrase of the flow package the steps rely on lives here.
"""

import time
import tomllib
import uuid
from datetime import timedelta
from decimal import Decimal

import psycopg

from pages import shop_database as db
from pages.connector_project import FIRST_VERSION, MODULE, PACKAGE, ConnectorProject
from pages.database_commands import Result
from pages.workers import DELIVERY_ENDED_STATES
from support import stack

POSTGRES_PACKAGE = "fcon-connector-postgres"
CONNECTION = "shop-db"
SIDES = ("read", "write")
PASSWORD = "password"  # the connection's secret, per side
TLS_MODE = "tls_mode"
NO_TLS, TLS_WITHOUT_CHECK = "disable", "require"  # the TLS modes the scenarios set; verify-full when not set

ORDERS = "orders"  # the dataset reading the shop's table of orders
PAID_ORDERS = "paid-orders"  # the dataset reading the query of the paid orders
ORDERS_IN, PAID_ORDERS_IN = "orders-in", "paid-orders-in"  # flows reading a dataset into memory only
ORDERS_OUT = "orders-out"  # the flow sending the orders to the route "order-copy" or "order-log"
ORDER_COPY, ORDER_LOG = "order-copy", "order-log"  # the routes, by their names in the flow package
UPSERT, REPLACE_SLICE, APPEND = "upsert", "replace_slice", "append"
OPERATIONS = (UPSERT, REPLACE_SLICE, APPEND)
PAID_QUERY = "SELECT * FROM orders WHERE status = 'paid'"
WHOLE_DELETE_CAP = 1.0  # a full read may delete every order: the scenarios delete one of two
DELETES = {"remove the row": "apply", "leave the row": "skip", "mark it in": "soft"}  # by the words' choice

# The hub's words and states for a delivery and a reverse (the deliveries' ledger).
APPLIED, REVERSED = "applied", "reversed"
DATA, REVERSE, REASON_FLAG = "data", "reverse", "--reason"
REVERSE_ENDS_WITHIN_S = 90  # the worker's next look for work, its host's start and the reverse
POLL_S = 1.0

# What the package says (fcon_connector_postgres), as the steps check it.
NO_LONGER_HOLDS = "the record of changes no longer holds delivery %s"
MISSING = ("the record of changes public.fcon_change is missing",
           "create it with the SQL in the package's README (fcon_connector_postgres/change_table.sql)")  # fmt: skip
OFFERS_NO_TLS = "offers no TLS"
MAY_NOT_READ = "the read side may not read the table %s"

_FLOW_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A shop's flows through its database: a package of the acceptance suite."
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "%(connector)s"]
"""
_FCON_TOML = "# The contract of the flow library this package is written for.\ncontract = 1\n"
_FLOW_INIT = '"""A shop\'s flows through its database: written by the acceptance suite."""\n'
_FLOWS_HEAD = '''"""A shop's flows through its database: version %(version)s.

Read and written through a built-in connector package, by the names of its streams and operations.
"""

from datetime import timedelta

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

from %(connector_module)s import package as %(code)s
'''
TABLE_DATASET = ('\n%(variable)s = fc.Dataset("%(dataset)s", source=%(code)s.stream("table", connection="%(connection)s", '
                 'table="%(table)s", key="%(key)s"%(options)s)%(change)s)\n')  # fmt: skip
_NAMED_BY_EVENTS = ", change=fc.Events()"  # the dataset is told of changes by events, and fetches each
STORED_WITHIN_S = 90  # a worker's start, its host's, a few seconds until the events are sealed, and the fetch
_PAID_ORDERS = ('\npaid_orders = fc.Dataset("%(dataset)s", source=%(code)s.stream("query", connection="%(connection)s", '
                'sql=%(sql)r, key="%(key)s", cursor="%(cursor)s"))\n')  # fmt: skip
_BY_STORE = ('\norders = fc.Dataset("%(dataset)s", source=fc.Slices("%(field)s", [\n%(rows)s]), key="%(key)s", '
             'change=fc.Full())\n')  # fmt: skip
_STORE_ROW = '    fc.Slice("%(store)s", source=%(code)s.stream("query", connection="%(connection)s", sql=%(sql)r, key="%(key)s")),\n'
STORE_QUERY = "SELECT * FROM orders WHERE store = '%s'"
# A flow reading a dataset into memory, by the dataset: the flow, the dataset's variable in the code, the copy's name.
_INTO_MEMORY_OF = {ORDERS: (ORDERS_IN, "orders", "order-copies"), PAID_ORDERS: (PAID_ORDERS_IN, "paid_orders", "paid-copies")}
_INTO_MEMORY = '\n%(variable)s = fc.Flow("%(flow)s", %(dataset)s, to=[MemoryDestination("%(copies)s")])\n'
_ROUTE = ('\norders_out = fc.Flow("%(flow)s", orders, to=[fc.Route(%(code)s.operation("%(operation)s", '
          'connection="%(connection)s", table="%(table)s", key="%(key)s"%(options)s), name="%(route)s"%(route_options)s)])\n')  # fmt: skip

_DELIVERIES = """
    SELECT delivery.id::text, delivery.state, (
        SELECT string_agg(coalesce(attempt.error_message, ''), ' | ' ORDER BY attempt.number)
        FROM fcon.delivery_attempt AS attempt
        WHERE attempt.tenant_id = delivery.tenant_id AND attempt.delivery_id = delivery.id
    ), (
        SELECT count(*) FROM fcon.task AS task
        WHERE task.tenant_id = delivery.tenant_id AND task.delivery_id = delivery.id AND task.state = 'failed'
    )
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE route.name = %(name)s
    ORDER BY delivery.created_at
"""
_APPLIED_ATTEMPT = """
    SELECT started_at, ended_at FROM fcon.delivery_attempt
    WHERE delivery_id = %(id)s AND state = 'succeeded' ORDER BY number DESC LIMIT 1
"""
_DELETED = """
    SELECT coalesce(sum(version.deleted), 0) FROM fcon.version AS version
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE dataset.name = %(name)s AND version.state = 'sealed'
"""
_READ_COUNTS = "SELECT records_read FROM fcon.task WHERE run_id = %(id)s AND kind = 'read' ORDER BY created_at"


class Connector:
    """A built-in connector package of the workspace, and the name the flow's code gives it ("postgres")."""

    def __init__(self, package, code):
        self.package, self.code = package, code
        self.module = package.replace("-", "_")
        self.folder = stack.REPO_ROOT / "packages" / "connectors" / package
        project = tomllib.loads((self.folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.version = project["version"]


class Delivery:
    """A delivery of a route as the hub's ledger holds it: its id, its state, its attempts' messages, its failed tasks."""

    def __init__(self, row):
        self.id, self.state, messages, self.failed_tasks = row
        self.messages = messages or ""

    def __repr__(self):
        return "delivery %s %s (%s; %d failed task(s))" % (self.id, self.state, self.messages, self.failed_tasks)


def code_options(**given):
    """Options as the flow's code gives them: ', cursor="updated_at", overlap=timedelta(minutes=10)'."""
    shown = []
    for name, value in given.items():
        if isinstance(value, timedelta):
            shown.append(", %s=timedelta(minutes=%d)" % (name, value.total_seconds() // 60))
        elif value is not None:
            shown.append(", %s=%r" % (name, value))
    return "".join(shown)


class PostgresProject(ConnectorProject):
    """The scenario's shop database and its flow package: declared, recorded, its connection set, run and delivered.

    The DuckDB scenarios' project (pages/duckdb_project.py) is this one with its own connector package,
    connections and shop."""

    connector = Connector(POSTGRES_PACKAGE, "postgres")
    connection = CONNECTION  # the connection the routes write through
    source_connection = CONNECTION  # the connection the dataset "orders" is read through
    into_memory_of = _INTO_MEMORY_OF
    missing = MISSING  # what the package says of a record of changes that isn't there

    def __init__(self, world, catalog, workers, connections):
        super().__init__(world, catalog, workers, connections)
        self.shop = self._shop(world)
        self.workers_catalog = catalog  # pages/catalog_commands.py: the operator's `fcon settings set`
        self.connector_installed = False
        self.flow = None  # the flow "the flow" means: the one declared last
        self.route = None  # the route the scenario's deliveries go to
        self.tls_mode = NO_TLS  # what both sides are set to; None leaves it unset
        self.sides_set = False
        self.runs_of_flow = []  # the ids of the runs of the scenario's flow, in order
        self.stored_before = []  # the dataset's records stored before the latest run
        self.reversed = None  # the delivery the operator reversed

    def close(self):
        """The scenario's folders, and its shop database with its users."""
        super().close()
        self.shop.close()

    def _shop(self, world):
        """The scenario's shop, where the connector reads and writes."""
        return db.ShopDatabase(world)

    def is_connection(self, name):
        """Whether a connection the words name is the shop's."""
        return name == self.connection

    # -- the flow package -------------------------------------------------------------

    def ensure_installed(self):
        """The connector package installed where the flow's code finds it, unless it is."""
        if not self.connector_installed:
            self._install(self.connector.folder, self.connector.package, self.connector.version)
            self.connector_installed = True

    def _installed_note(self):
        return "with %s %s" % (self.connector.package, self.connector.version)

    def _write_flow_package(self):
        names = {"package": PACKAGE, "version": self.version, "connector": self.connector.package,
                 "connector_module": self.connector.module, "code": self.connector.code}  # fmt: skip
        code = self.site / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (self.folder / "pyproject.toml").write_text(_FLOW_PYPROJECT % names, encoding="utf-8")
        (self.folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_FLOW_INIT, encoding="utf-8")
        (code / "flows.py").write_text(_FLOWS_HEAD % names + "".join(self.declared.values()), encoding="utf-8")

    # -- what the developer declares ----------------------------------------------------

    def declare_orders(self, cursor=db.CHANGE_COLUMN, overlap=None, delete_cap=None, change=""):
        """The dataset "orders" reading the shop's table of orders, by the change column `cursor` with the look-back
        `overlap`, or whole when `cursor` is None; `change` is the dataset's own way, in the code's words."""
        options = code_options(cursor=cursor, overlap=overlap, delete_cap=delete_cap)
        names = {"variable": "orders", "dataset": ORDERS, "code": self.connector.code, "connection": self.source_connection,
                 "table": db.ORDERS, "key": db.ORDER_KEY, "options": options, "change": change}  # fmt: skip
        self.declared["orders"] = TABLE_DATASET % names
        self.latest_dataset = ORDERS

    def declare_orders_named_by_events(self):
        """The dataset "orders" told of changes by events that only name an order, each fetched from the shop's table."""
        self.declare_orders(cursor=None, change=_NAMED_BY_EVENTS)
        self.read_into_memory()

    def tell_of(self, order_id):
        """The shop's event naming the order pushed (`fcon data push`), the flow switched on and a worker running."""
        self.ensure_recorded()
        if not self.workers.is_running():
            switched = self.workers_catalog.set(self.full_name(self.flow), "switch", "on")
            assert switched.ended_well(), "the flow was not switched on: %r" % switched
            self.workers.folders[(PACKAGE, self.recorded[-1])] = self.folder
            self.workers.start_versions((PACKAGE, self.recorded[-1]))
        file = self.folder / "event.jsonl"
        file.write_text('{"id": "%s", "key": "%d"}\n' % (uuid.uuid4().hex, order_id), encoding="utf-8")
        pushed = self._fcon([DATA, "push", self.full_name(ORDERS), str(file)])
        assert pushed.ended_well(), "the event was not taken: %r" % pushed

    def comes_to(self, holds, what):
        """Why `holds()` never came true in time, naming `what`, if it did not."""
        deadline = time.monotonic() + STORED_WITHIN_S
        while not holds():
            if time.monotonic() > deadline:
                return "the dataset did not come to %s within %d s: %r; the worker printed:\n%s" % (
                    what, STORED_WITHIN_S, self.stored(ORDERS), self.workers.output())  # fmt: skip
            time.sleep(POLL_S)
        return None

    def comes_to_hold_total(self, order_id, total):
        """Why the dataset's newest version of the order never had that total, if it did not."""
        def holds():
            totals = [record[db.TOTAL] for record in self.stored(ORDERS) if int(record[db.ORDER_KEY]) == order_id]
            return bool(totals) and Decimal(str(totals[-1])) == total  # stored as text, "60.00"

        return self.comes_to(holds, "hold order %d with the total %s" % (order_id, total))

    def comes_to_delete_one(self):
        """Why no record of the dataset "orders" was deleted, if none was."""
        def holds():
            with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
                return connection.execute(_DELETED, {"name": self.full_name(ORDERS)}).fetchone()[0] == 1

        return self.comes_to(holds, "delete the order")

    def declare_orders_by_store(self, stores):
        """The dataset "orders" sliced by store: a table of slices, a row per store reading that store's orders whole."""
        rows = "".join(_STORE_ROW % {"store": store, "code": self.connector.code, "connection": self.source_connection,
                                     "sql": STORE_QUERY % store, "key": db.ORDER_KEY} for store in stores)  # fmt: skip
        self.declared["orders"] = _BY_STORE % {"dataset": ORDERS, "field": db.STORE, "rows": rows, "key": db.ORDER_KEY}
        self.latest_dataset = ORDERS

    def read_into_memory(self, dataset=ORDERS):
        """A flow reading the dataset into memory only: "the flow" from now on."""
        flow, variable, copies = self.into_memory_of[dataset]
        self.declared[flow] = _INTO_MEMORY % {"variable": variable + "_in", "flow": flow, "dataset": variable,
                                              "copies": copies}  # fmt: skip
        self.flow = flow

    def declare_paid_orders(self):
        """The dataset "paid-orders" reading the query of the paid orders, by their change column."""
        names = {"dataset": PAID_ORDERS, "code": self.connector.code, "connection": self.connection,
                 "sql": PAID_QUERY, "key": db.ORDER_KEY, "cursor": db.CHANGE_COLUMN}  # fmt: skip
        self.declared["paid_orders"] = _PAID_ORDERS % names
        self.latest_dataset = PAID_ORDERS

    def send_to_copy(self, operation=UPSERT, deletes=None, soft_column=None):
        """The flow "orders-out" sending the orders to the route "order-copy": by key, or replacing slices; its
        deletes as the flow chose ("apply", "skip" or "soft" in `soft_column`). "The flow" from now on."""
        options = code_options(deletes=deletes, soft_column=soft_column)
        route_options = ', write_mode="replace_slice"' if operation == REPLACE_SLICE else ""
        self._send(ORDER_COPY, operation, db.ORDER_COPY, options, route_options)

    def send_to_log(self):
        """The flow "orders-out" appending the orders to the route "order-log", each change a row. "The flow" from now on.

        An appending route names a dedupe key: an order's change time, which each change of it moves."""
        self._send(ORDER_LOG, APPEND, db.ORDER_LOG, "", ', write_mode="append", dedupe_key="%s"' % db.CHANGE_COLUMN)

    def _send(self, route, operation, table, options, route_options):  # noqa: PLR0913 - the route, as the code names it
        if "orders" not in self.declared:
            self.declare_orders()
        names = {"flow": ORDERS_OUT, "code": self.connector.code, "operation": operation,
                 "connection": self.connection, "table": table, "key": db.ORDER_KEY, "options": options,
                 "route": route, "route_options": route_options}  # fmt: skip
        self.declared["orders_out"] = _ROUTE % names
        self.flow, self.route = ORDERS_OUT, route

    # -- recording, and the connection's sides -------------------------------------------

    def ensure_recorded(self):
        """The flow package recorded, and the connection's sides set, unless they are."""
        self.shop.ensure_made()
        if not self.recorded:
            self.write_catalog("%s %s" % (PACKAGE, FIRST_VERSION))
        if not self.sides_set:
            self.set_sides()

    def set_sides(self):
        """As setup: each side of the connection set to the shop database and its own user, TLS by the scenario."""
        if not self.recorded:
            self.write_catalog("%s %s" % (PACKAGE, FIRST_VERSION))
        values = {"host": self.shop.host, "port": self.shop.port, "database": self.shop.name}
        if self.tls_mode is not None:
            values[TLS_MODE] = self.tls_mode
        for side in SIDES:
            for setting, value in {**values, "user": self.shop.users[side]}.items():
                self.connections.has_set_side_setting(CONNECTION, side, setting, value)
            self.connections.has_set_side_secret(CONNECTION, side, PASSWORD, self.shop.passwords[side])
        self.sides_set = True

    def test(self):
        """The operator tests the shop's connection with the flow package's code."""
        self.ensure_recorded()
        return self.connections.test(self.connection, folder=self.folder)

    # -- runs and deliveries ----------------------------------------------------------------

    def _queue(self):
        """A run of the scenario's flow at the recorded version, a worker for the flow package started unless one runs."""
        self.ensure_recorded()
        if self.workers.is_running():
            return self.workers.queue_project_flow(self.folder, PACKAGE, self.flow, self.recorded[-1])
        return self._run(self.flow)

    def run(self):
        """A run of the scenario's flow, to its successful end, and the deliveries it made, each applied."""
        before = len(self.deliveries())
        self.stored_before = self.stored(self.latest_dataset) if self.runs_of_flow else []
        run_id = self._queue()
        self.runs_of_flow.append(run_id)
        why = self.workers.run_succeeded(run_id)
        if why:
            raise AssertionError(why)
        if self.route is not None:
            made = self.wait_for_deliveries(before)
            not_applied = [delivery for delivery in made if delivery.state != APPLIED]
            if not_applied:
                raise AssertionError("the run's deliveries did not apply: %r\n%s" % (made, self.workers.output()))

    def run_failing(self):
        """A run of the scenario's flow, queued: its id. Its end is for the step that checks it."""
        run_id = self._queue()
        self.runs_of_flow.append(run_id)
        return run_id

    def deliveries(self):
        """The deliveries of the scenario's route, in the order they were made."""
        if self.route is None or not self.recorded:
            return []
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            rows = connection.execute(_DELIVERIES, {"name": self.full_name(self.route)}).fetchall()
        return [Delivery(row) for row in rows]

    def wait_for_deliveries(self, before):
        """The route's deliveries made after the first `before`, once there is one and every one has ended."""
        deadline = time.monotonic() + stack.COMMAND_TIMEOUT_S
        while time.monotonic() < deadline:
            made = self.deliveries()[before:]
            if made and all(delivery.state in DELIVERY_ENDED_STATES for delivery in made):
                return made
            time.sleep(POLL_S)
        raise AssertionError("the route %s's deliveries did not end: %r\n%s" % (self.route, self.deliveries(),
                                                                              self.workers.output()))  # fmt: skip

    def latest_delivery(self):
        """The route's latest delivery."""
        made = self.deliveries()
        if not made:
            raise AssertionError("the route %s has no delivery" % self.route)
        return made[-1]

    def delivery_failed_saying(self, *texts):
        """Why no delivery of the route ended failed, saying every one of `texts`, if none did."""
        return self.workers.route_delivery_failed_saying(self.full_name(self.route), *texts)

    def delivered_between(self):
        """(when the latest delivery's applied attempt started, when it ended), as the hub recorded them."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(_APPLIED_ATTEMPT, {"id": self.latest_delivery().id}).fetchone()

    def reverse_latest(self, reason):
        """The operator reverses the route's latest delivery (`fcon data reverse`), and the worker makes the reverse:
        waited for until the delivery is reversed or its reverse failed."""
        self.reversed = self.latest_delivery()
        result = self._fcon([DATA, REVERSE, self.reversed.id, REASON_FLAG, reason])
        if not result.ended_well():
            raise AssertionError("the reverse was not asked for: %r" % result)
        deadline = time.monotonic() + REVERSE_ENDS_WITHIN_S
        while time.monotonic() < deadline:
            now = self._delivery(self.reversed.id)
            if now.state == REVERSED or now.failed_tasks:
                return
            time.sleep(POLL_S)
        raise AssertionError("the reverse did not end: %r\n%s" % (self._delivery(self.reversed.id), self.workers.output()))

    def _delivery(self, delivery_id):
        return next(delivery for delivery in self.deliveries() if delivery.id == delivery_id)

    def reverse_failed_saying(self, *texts):
        """Why the reversed delivery's reverse did not fail, saying every one of `texts`, if it did not."""
        now = self._delivery(self.reversed.id)
        if now.state != REVERSED and now.failed_tasks and all(text in now.messages for text in texts):
            return None
        return "expected the reverse to fail, saying %r; %r" % (texts, now)

    def _fcon(self, arguments):
        """An `fcon` command on the scenario's database, as the operator runs it."""
        settings = {"FCON_DATABASE_URL": self.world.scenario_database, "PYTHONIOENCODING": "utf-8"}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        self.world.screen.command("fcon " + " ".join(arguments), out + err, code)
        return Result(" ".join(arguments), code, out, err, timed_out)

    # -- what the reads stored ------------------------------------------------------------

    def stored(self, dataset):
        """The records the dataset's sealed versions hold, version by version."""
        asked = {"package": PACKAGE, "dataset": dataset, "state": "sealed"}
        return self.workers.engine_work("stored", asked)["records"]

    def order_ids_stored(self, dataset):
        """The order numbers the dataset's sealed versions hold, sorted."""
        return sorted(int(record[db.ORDER_KEY]) for record in self.stored(dataset))

    def order_ids_added(self):
        """The order numbers the latest run's version added to the dataset, sorted."""
        added = self.stored(self.latest_dataset)[len(self.stored_before):]
        return sorted(int(record[db.ORDER_KEY]) for record in added)

    def read_counts(self):
        """How many records each run of the flow read, run by run."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return [row[0] for run_id in self.runs_of_flow
                    for row in connection.execute(_READ_COUNTS, {"id": run_id}).fetchall()]  # fmt: skip

    def read_failed_saying(self, text):
        """Why the latest run of the flow did not fail, its read saying `text`, if it did not."""
        return self.workers.run_failed_saying(self.runs_of_flow[-1], text)
