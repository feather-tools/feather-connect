"""The DuckDB-connector scenarios' project: the flow package "shop-flows", which writes into the shop's DuckDB file
(pages/shop_file.py) and reads it back through the built-in connector package for DuckDB and MotherDuck.

It is the Postgres-connector scenarios' project (pages/postgres_project.py) with the package
`fcon-connector-duckdb` in its place: the same dataset "orders", flow "orders-out" and routes
"order-copy" and "order-log", delivered, waited for and reversed the same way. What differs:

- the dataset "orders" is read from the till's file, through the connection "till-file"; the routes
  write the shop's file, through the connection "shop-file";
- two more datasets read the shop's file: "reported-orders", the table a route wrote, by its change
  column with a look-back; and "store-totals", the query of the total per store, read whole;
- both sides of "shop-file" name the shop's file, or the MotherDuck database a scenario names, whose
  token no scenario sets: MotherDuck is never called.

Every name, code text and phrase of the flow package the steps rely on lives here.
"""

import platform
import sys
import time
from decimal import Decimal

from pages import postgres_project as pg
from pages import shop_database as db
from pages.connector_project import PACKAGE
from pages.postgres_project import SIDES, TABLE_DATASET, Connector, PostgresProject, code_options
from pages.shop_file import ShopFile
from pages.workers import DELIVERY_ENDED_STATES
from support import stack

DUCKDB_PACKAGE = "fcon-connector-duckdb"
CONNECTION, TILL_CONNECTION = "shop-file", "till-file"
DATABASE = "database"  # the connection's setting: a file's path, or md:<name>
MOTHERDUCK_DATABASE = "md:%s"

REPORTED_ORDERS = "reported-orders"  # the dataset reading the table a route wrote
STORE_TOTALS = "store-totals"  # the dataset reading the query of the total per store
TOTALS_QUERY = "SELECT store, sum(total) AS total FROM order_copy GROUP BY store"
READING_VERSION = "1.1"  # the flow package's version that also reads the shop's file

# What the package says (fcon_connector_duckdb), as the steps check it.
BUSY = "the file %s is busy: "
HOLDS_IT = "(process %d) has it open"
HOLDS_ANOTHER = "another program has it open"  # a worker on Windows, where DuckDB names nobody
NO_FILE = "there is no file %s on the machine %s"
MISSING = ("the record of changes main.fcon_change is missing",
           "create it with the SQL in the package's README (fcon_connector_duckdb/change_table.sql)")  # fmt: skip
NEEDS_TOKEN = "MotherDuck needs an access token"
POLL_S = 0.5

_STORE_TOTALS = ('\nstore_totals = fc.Dataset("%(dataset)s", source=%(code)s.stream("query", connection="%(connection)s", '
                 'sql=%(sql)r, key="%(key)s"))\n')  # fmt: skip


class DuckDBProject(PostgresProject):
    """The scenario's shop file and its flow package: declared, recorded, its connections set, run and delivered."""

    connector = Connector(DUCKDB_PACKAGE, "duckdb")
    connection = CONNECTION
    source_connection = TILL_CONNECTION
    missing = MISSING
    into_memory_of = {pg.ORDERS: (pg.ORDERS_IN, "orders", "order-copies"),
                      REPORTED_ORDERS: ("reported-orders-in", "reported_orders", "reported-copies"),
                      STORE_TOTALS: ("store-totals-in", "store_totals", "totals-copies")}  # fmt: skip

    def __init__(self, world, catalog, workers, connections, server):  # noqa: PLR0913 - the page objects it uses
        super().__init__(world, catalog, workers, connections, server)
        self.motherduck = None  # the MotherDuck database both sides of "shop-file" name instead of the file

    def _shop(self, world):
        return ShopFile(world)

    @property
    def in_use(self):
        """Whether the scenario has a shop's file: its shared steps then mean this project."""
        return self.shop.made

    # -- what the developer declares ----------------------------------------------------

    def declare_reported_orders(self, overlap=None):
        """The dataset "reported-orders" reading the table a route wrote, by its change column with a look-back."""
        options = code_options(cursor=db.CHANGE_COLUMN, overlap=overlap)
        names = {"variable": "reported_orders", "dataset": REPORTED_ORDERS, "code": self.connector.code,
                 "connection": CONNECTION, "table": db.ORDER_COPY, "key": db.ORDER_KEY, "options": options,
                 "change": ""}  # fmt: skip
        self.declared["reported_orders"] = TABLE_DATASET % names
        self.latest_dataset = REPORTED_ORDERS

    def declare_store_totals(self):
        """The dataset "store-totals" reading the query of the total per store, whole."""
        self.declared["store_totals"] = _STORE_TOTALS % {"dataset": STORE_TOTALS, "code": self.connector.code,
                                                         "connection": CONNECTION, "sql": TOTALS_QUERY,
                                                         "key": db.STORE}  # fmt: skip
        self.latest_dataset = STORE_TOTALS

    def record_again(self):
        """What the developer declared since the first version, recorded as the next one; its worker starts with the
        next run, in place of the one that runs the first."""
        stack.stop(self.workers.process)
        self.route = None  # the next run only reads
        self.write_catalog("%s %s" % (PACKAGE, READING_VERSION))

    # -- the connections' sides ------------------------------------------------------------

    def set_sides(self):
        """As setup: each connection the flow's code names set: "shop-file" to the shop's file or the MotherDuck
        database, "till-file" to the till's file."""
        shop = str(self.shop.path) if self.motherduck is None else MOTHERDUCK_DATABASE % self.motherduck
        code = "".join(self.declared.values())
        databases = {CONNECTION: shop, TILL_CONNECTION: str(self.shop.till)}
        for connection, database in databases.items():
            for side in SIDES if '"%s"' % connection in code else ():
                self.connections.has_set_side_setting(connection, side, DATABASE, database)
        self.sides_set = True

    # -- deliveries to a file that is busy, or not there ---------------------------------------

    def delivery_waits_for(self, program_id):
        """Why the latest delivery is not to be tried again, saying the file is busy and that program holds it, if not.

        DuckDB for Windows names no program that holds a file, so there the connector says "another program": the
        spec names the program "when the worker can see it", and CI's workers, on Linux, can."""
        holder = HOLDS_ANOTHER if sys.platform == "win32" else HOLDS_IT % program_id
        said = (BUSY % self.shop.path, holder)
        deadline = time.monotonic() + stack.COMMAND_TIMEOUT_S
        made = []
        while time.monotonic() < deadline:
            made = self.deliveries()
            if made and all(text in made[-1].messages for text in said):
                ended = made[-1].state in DELIVERY_ENDED_STATES
                return "the delivery ended instead of waiting: %r" % made[-1] if ended else None
            time.sleep(POLL_S)
        return "no delivery said %r: %r\n%s" % (said, made, self.workers.output())

    def missing_file_said(self):
        """What a delivery to a file that isn't there says: the file, and the worker's machine, this one."""
        return NO_FILE % (self.shop.path, platform.node())

    # -- what the reads stored ------------------------------------------------------------

    def store_totals_stored(self):
        """The total each store has in the dataset "store-totals"."""
        return {record[db.STORE]: Decimal(str(record[db.TOTAL])) for record in self.stored(STORE_TOTALS)}
