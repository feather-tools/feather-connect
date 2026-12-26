"""The shop's file of the DuckDB-connector scenarios: a DuckDB database file of the scenario's own, outside Feather Connect.

Made fresh for each scenario in a temporary folder, with the till's file beside it, and removed at
its end. The till's file holds the shop's orders, where the dataset "orders" is read from, so that
a scenario can have the shop's file busy or missing while the orders are still read. Their tables
are the Postgres-connector scenarios' (pages/shop_database.py), in DuckDB's types:

- the till's file: `orders`, with their store, status, total and change time (`updated_at`);
- the shop's file: `order_copy`, without an index on its key, where a route writes the orders by key; `order_log`, where a route
  appends them; and `fcon_change`, the record of changes, made from the SQL the package ships
  (`fcon_connector_duckdb/change_table.sql`) as an operator makes it, unless a scenario says it has
  not been created.

A report program, a Python program of its own, holds the shop's file open while a scenario says so.
One program at a time may write a DuckDB file, so every question opens it only for a moment, trying
again while a worker has it. The suite reads the package's SQL file and never imports the package.
"""

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import duckdb

from pages.shop_database import CHANGE_TABLE, ORDER_COPY, ORDER_KEY, ORDER_LOG, ORDERS, ShopTables
from support import stack

CHANGE_TABLE_SQL = stack.REPO_ROOT / "packages/connectors/fcon-connector-duckdb/src/fcon_connector_duckdb/change_table.sql"
OPENED_WITHIN_S = 30  # a worker holds the file only while it writes a block or takes a read's rows out
POLL_S = 0.1
BUSY = "Could not set lock on file"  # DuckDB's words for a file another program has open

_COLUMNS = "order_id INTEGER%s, store VARCHAR, status VARCHAR, total DECIMAL(10, 2), updated_at TIMESTAMPTZ"
_TILL_TABLES = "CREATE TABLE %s (%s)" % (ORDERS, _COLUMNS % " PRIMARY KEY")
_SHOP_TABLES = "CREATE TABLE %s (%s, deleted_at TIMESTAMPTZ); CREATE TABLE %s (%s)" % (
    ORDER_COPY, _COLUMNS % "", ORDER_LOG, _COLUMNS % "")  # fmt: skip
# The report program: it opens the file for reading, says so, and keeps it open until its input closes.
_REPORT = "import duckdb, sys; held = duckdb.connect(sys.argv[1], read_only=True); print('open', flush=True); sys.stdin.read()"


class ShopFile(ShopTables):
    """The scenario's shop file and till file: made on first use, their tables, what they hold, and the report program."""

    def __init__(self, world):
        self.world = world
        self.folder = None
        self.report = None  # the report program, while it has the shop's file open

    @property
    def made(self):
        return self.folder is not None

    @property
    def path(self):
        """The shop's file, by its full path, there or not."""
        return self.folder / "shop.duckdb"

    @property
    def till(self):
        """The till's file, by its full path."""
        return self.folder / "till.duckdb"

    # -- making the files, and removing them -----------------------------------------------

    def make(self, with_file=True, with_change_table=True):
        """The till's file and, unless said otherwise, the shop's file with its tables and its record of changes."""
        if self.made:
            raise AssertionError("the scenario's shop file is made already")
        self.folder = Path(tempfile.mkdtemp(prefix="fcon-shop-file-"))
        self._run(self.till, _TILL_TABLES)
        if with_file:
            self._run(self.path, _SHOP_TABLES)
            if with_change_table:
                self._run(self.path, CHANGE_TABLE_SQL.read_text(encoding="utf-8"))
        self.world.screen.note("the shop's file %s%s" % (self.path, "" if with_file else " not there"))

    def ensure_made(self):
        """The shop's file, as a scenario that says nothing of it starts: made now, unless it is."""
        if not self.made:
            self.make()

    def close(self):
        """The report program stopped, and the files removed with their folder."""
        self.close_report()
        if self.made:
            shutil.rmtree(self.folder, ignore_errors=True)

    # -- opening them ----------------------------------------------------------------------

    def _open(self, path, read_only=False):
        """The file, opened once no other program has it; the till's and the shop's are only ever made in `make`."""
        deadline = time.monotonic() + OPENED_WITHIN_S
        while True:
            try:
                return duckdb.connect(str(path), read_only=read_only)
            except duckdb.IOException as err:
                if BUSY not in str(err) or time.monotonic() > deadline:
                    raise
            time.sleep(POLL_S)

    def _run(self, path, statement, params=None):
        with self._open(path) as opened:
            opened.execute(statement, params)

    def _file_of(self, table):
        return self.till if table == ORDERS else self.path

    def _put(self, table, row, replacing=True):
        """A row added to the table, in place of the rows of its key when `replacing`."""
        if replacing:
            self._run(self._file_of(table), "DELETE FROM %s WHERE %s = ?" % (table, ORDER_KEY), [row[ORDER_KEY]])
        statement = "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(row), ", ".join("?" * len(row)))
        self._run(self._file_of(table), statement, list(row.values()))

    # -- the report program ------------------------------------------------------------------

    def open_report(self):
        """The report program started, once it has the shop's file open."""
        self.report = subprocess.Popen(  # noqa: S603 - our own Python, our own program
            [sys.executable, "-c", _REPORT, str(self.path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)  # fmt: skip
        said = self.report.stdout.readline().strip()
        assert said == "open", "the report program could not open the shop's file: it said %r" % said
        self.world.screen.note("a report program (process %d) has %s open" % (self.report.pid, self.path))

    def close_report(self):
        """The report program ended, the shop's file closed again; nothing when none runs."""
        if self.report is not None:
            self.report.communicate("", timeout=stack.COMMAND_TIMEOUT_S)
            self.report = None
            self.world.screen.note("the report program closed the shop's file")

    # -- what the files hold -------------------------------------------------------------------

    def holds_orders(self, *orders):
        """The till's orders table holds these orders, each added or put in place of its row."""
        for order in orders:
            self._put(ORDERS, order.row(with_change_column=True))
        self.world.screen.note("the till's orders hold %s" % ", ".join(str(order.order_id) for order in orders))

    def delete_order(self, order_id):
        """The order removed from the till's orders table."""
        self._run(self.till, "DELETE FROM %s WHERE %s = ?" % (ORDERS, ORDER_KEY), [order_id])
        self.world.screen.note("order %d deleted from the till's orders" % order_id)

    def copy_holds(self, *orders):
        """The copy of the orders in the shop's file holds these orders, written by the shop's own program."""
        for order in orders:
            self._put(ORDER_COPY, order.row(with_change_column=True))

    def log_holds(self, *orders):
        """The log of the orders in the shop's file already holds a row for each of these orders."""
        for order in orders:
            self._put(ORDER_LOG, order.row(with_change_column=True), replacing=False)

    def move_changes_back(self, days):
        """Every change the record of changes holds, as if it had been written `days` earlier: the record's own times
        move, as time passing would move them; nothing else changes."""
        self._run(self.path, "UPDATE %s SET written_at = written_at - to_days(?)" % CHANGE_TABLE, [days])
        self.world.screen.note("the record of changes' times moved back %d days" % days)

    def _query(self, path, query):
        with self._open(path, read_only=True) as opened:
            found = opened.execute(query)
            names = [column[0] for column in found.description]
            return [dict(zip(names, row, strict=True)) for row in found.fetchall()]

    def rows(self, table):
        """The table's rows, each a dict of its columns, in the order of their order number."""
        return self._query(self._file_of(table), "SELECT * FROM %s ORDER BY %s" % (table, ORDER_KEY))

    def change_records(self):
        """The rows of the record of changes."""
        return self._query(self.path, "SELECT * FROM %s" % CHANGE_TABLE)
