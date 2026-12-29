"""The shop's database of the Postgres-connector scenarios: a database of its own, outside Feather Connect.

Made fresh for each scenario on the Postgres server the run uses (the development container, or
the CI job's service: `ACCEPTANCE_ADMIN_DATABASE_URL`), and dropped at its end with the two users
it made: a read user that may only read the orders, and a write user that may write the copy of
the orders, their log and the record of changes. The server offers no TLS. Its tables:

- `orders`: the shop's orders, keyed by `order_id`, with their store, status, total and the time
  each last changed (`updated_at`), unless a scenario makes it without that column;
- `order_copy`: where a route writes the orders by key, with `deleted_at` for a delete marked;
- `order_log`: where a route appends the orders, without a key of its own;
- the tables a template's project makes with its own SQL (`run_statements`, pages/template_project.py);
- `fcon_change`: the record of changes, made from the SQL the package ships
  (`fcon_connector_postgres/change_table.sql`) as an operator makes it, unless a scenario says it
  has not been created.

The suite reads the package's SQL file, as an operator does, and never imports the package. It
touches the database directly to set up what the shop holds, to ask what its tables hold, and
to move the times the record of changes recorded back, as time passing would. Every table,
column, user and phrase the steps rely on lives here. `ShopTables` holds the questions the DuckDB scenarios'
shop files (pages/shop_file.py) answer too.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
from psycopg import conninfo, sql
from psycopg.rows import dict_row

from support import stack

ORDERS = "orders"
ORDER_COPY = "order_copy"
ORDER_LOG = "order_log"
ORDER_KEY = "order_id"
CHANGE_COLUMN = "updated_at"
STORE = "store"
STATUS = "status"
TOTAL = "total"
DELETED_AT = "deleted_at"  # where a delete marked in the copy keeps its time
PAID, WAITING_FOR_PAYMENT = "paid", "waiting for payment"
NORTH = "north"  # the store of an order the words give no store
CHANGE_TABLE = "fcon_change"  # the record of changes, in the schema public: the connection's default
CLOCK_MARGIN = timedelta(seconds=1)  # a time the package wrote, beside the hub's own: one clock, read by two
DEFAULT_TOTAL = Decimal("10.00")  # the total of an order the words give no total
FIRST_CHANGE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # when the first order the words give no time changed
CHANGE_TABLE_SQL = stack.REPO_ROOT / "packages/connectors/fcon-connector-postgres/src/fcon_connector_postgres/change_table.sql"

_ORDER_COLUMNS = """
    order_id integer PRIMARY KEY,
    store text NOT NULL,
    status text NOT NULL,
    total numeric(10, 2) NOT NULL"""
_CHANGE_COLUMN = ",\n    updated_at timestamptz NOT NULL"
_COPY_COLUMNS = """
    order_id integer PRIMARY KEY,
    store text,
    status text,
    total numeric(10, 2),
    updated_at timestamptz,
    deleted_at timestamptz"""
_LOG_COLUMNS = """
    order_id integer NOT NULL,
    store text,
    status text,
    total numeric(10, 2),
    updated_at timestamptz"""


@dataclass(frozen=True)
class Order:
    """One of the shop's orders, as a row of its tables holds it."""

    order_id: int
    store: str = NORTH
    status: str = PAID
    total: Decimal = DEFAULT_TOTAL
    updated_at: datetime | None = None

    def row(self, with_change_column):
        """The order as a row's columns and values, with the time it changed when the table has that column."""
        row = {ORDER_KEY: self.order_id, STORE: self.store, STATUS: self.status, TOTAL: self.total}
        if with_change_column:
            row[CHANGE_COLUMN] = self.updated_at or FIRST_CHANGE
        return row


def changed_at(clock_time):
    """The time an order changed, on the scenarios' day, from the words' clock time ("09:55")."""
    hours, minutes = (int(part) for part in clock_time.split(":"))
    return FIRST_CHANGE.replace(hour=hours, minute=minutes)


class ShopTables:
    """Questions about what the shop's tables hold, for any shop whose page object gives a table's `rows`."""

    def rows(self, table):
        """The table's rows, each a dict of its columns, in the order of their order number."""
        raise NotImplementedError

    def rows_of(self, table, order_id):
        """The table's rows of that order."""
        return [row for row in self.rows(table) if row[ORDER_KEY] == order_id]

    def order_ids(self, table):
        """The order numbers the table's rows hold, one per row, in order."""
        return [row[ORDER_KEY] for row in self.rows(table)]

    def holds_only(self, table, order_ids):
        """Why the table does not hold exactly one row for each of these orders, if it does not."""
        held = self.order_ids(table)
        return None if held == sorted(order_ids) else "the shop's %s holds the orders %r, not %r" % (table, held, order_ids)

    def holds_total(self, table, order_id, total):
        """Why the table does not hold exactly one row of that order, with that total, if it does not."""
        rows = self.rows_of(table, order_id)
        if len(rows) == 1 and rows[0][TOTAL] == Decimal(total):
            return None
        return "the shop's %s holds for order %d the rows %r, not one with the total %s" % (table, order_id, rows, total)

    def holds_totals(self, table, order_id, totals):
        """Why the table does not hold a row of that order for each of these totals, and no other, if it does not."""
        found = sorted(row[TOTAL] for row in self.rows_of(table, order_id))
        if found == sorted(Decimal(total) for total in totals):
            return None
        return "the shop's %s holds for order %d the totals %r, not %r" % (table, order_id, found, totals)

    def marked_between(self, table, order_id, column, started, ended):
        """Why the table's row of that order is not marked in `column` with a time from `started` to `ended`, if not."""
        rows = self.rows_of(table, order_id)
        marked = rows[0].get(column) if len(rows) == 1 else None
        if marked is not None and started <= marked <= ended:
            return None
        return "the shop's %s holds for order %d the rows %r, not one marked in %s from %s to %s" % (
            table, order_id, rows, column, started, ended)  # fmt: skip

    def store_of(self, table, order_id):
        """The store of the table's row of that order, or None when it has none or several."""
        rows = self.rows_of(table, order_id)
        return rows[0][STORE] if len(rows) == 1 else None


class ShopDatabase(ShopTables):
    """The scenario's shop database: made on first use, its users, its tables, and what they hold."""

    def __init__(self, world):
        self.world = world
        suffix = uuid.uuid4().hex[:8]
        self.name = "shop_%d_%s" % (stack.PORT, suffix)
        self.users = {"read": "shop_reader_%s" % suffix, "write": "shop_writer_%s" % suffix}
        self.passwords = {side: secrets.token_urlsafe(18) for side in self.users}
        self.made = False
        self.with_change_column = True
        server = conninfo.conninfo_to_dict(stack.ADMIN_DATABASE_URL)
        self.host = server.get("host", "127.0.0.1")
        self.port = str(server.get("port", "5432"))

    # -- making it, and dropping it ------------------------------------------------

    def _admin(self, database=None):
        """A connection as the server's administrator: to the shop's database, or to the server's own."""
        url = stack.ADMIN_DATABASE_URL if database is None else conninfo.make_conninfo(stack.ADMIN_DATABASE_URL,
                                                                                         dbname=database)  # fmt: skip
        return psycopg.connect(url, autocommit=True, connect_timeout=5)

    def make(self, with_change_column=True, with_change_table=True, with_own_tables=True):
        """The shop's database: its users, its tables (orders with or without their change column; none, for a project
        that brings its own) and, unless said otherwise, its record of changes; each user given only the rights the
        package's README names."""
        if self.made:
            raise AssertionError("the scenario's shop database is made already")
        self.with_change_column = with_change_column
        with self._admin() as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.name)))
            for side, user in self.users.items():
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(user), sql.Literal(self.passwords[side])))  # fmt: skip
        self.made = True
        orders = _ORDER_COLUMNS + (_CHANGE_COLUMN if with_change_column else "")
        reader, writer = (sql.Identifier(self.users[side]) for side in ("read", "write"))
        with self._admin(self.name) as shop:
            shop.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(sql.Identifier(self.name), reader,
                                                                                  writer))  # fmt: skip
            shop.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}, {}").format(reader, writer))
            if with_own_tables:
                for table, columns in ((ORDERS, orders), (ORDER_COPY, _COPY_COLUMNS), (ORDER_LOG, _LOG_COLUMNS)):
                    shop.execute(sql.SQL("CREATE TABLE {} ({})").format(sql.Identifier(table), sql.SQL(columns)))
                shop.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(ORDERS), reader))
                shop.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {}, {} TO {}").format(
                    sql.Identifier(ORDER_COPY), sql.Identifier(ORDER_LOG), writer))  # fmt: skip
        if with_change_table:
            self.create_change_table()
        self.world.screen.note("the shop's database %s made, with its read user and its write user%s"
                               % (self.name, "" if with_change_table else ", without its record of changes"))  # fmt: skip

    def ensure_made(self):
        """The shop's database, as a scenario that says nothing of it starts: made now, unless it is."""
        if not self.made:
            self.make()

    def create_change_table(self):
        """The record of changes, made from the package's SQL as the server's administrator, the write user let write it."""
        with self._admin(self.name) as shop:
            shop.execute(CHANGE_TABLE_SQL.read_text(encoding="utf-8"))
            shop.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(
                sql.Identifier(CHANGE_TABLE), sql.Identifier(self.users["write"])))  # fmt: skip

    def close(self):
        """The shop's database dropped, and its users with it."""
        if not self.made:
            return
        with self._admin() as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.name)))
            for user in self.users.values():
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(user)))

    # -- what the shop holds --------------------------------------------------------

    def _execute(self, statement, params=()):
        with self._admin(self.name) as shop:
            shop.execute(statement, params)

    def _put(self, table, row):
        """A row added to the table, or put in place of the row of its key."""
        columns = list(row)
        statement = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT ({}) DO UPDATE SET {}").format(
            sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)),
            sql.SQL(", ").join(sql.Placeholder() * len(columns)), sql.Identifier(ORDER_KEY),
            sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name)) for name in columns))  # fmt: skip
        self._execute(statement, list(row.values()))

    def holds_orders(self, *orders):
        """The shop's orders table holds these orders, each added or put in place of its row."""
        for order in orders:
            self._put(ORDERS, order.row(self.with_change_column))
        self.world.screen.note("the shop's orders hold %s" % ", ".join(str(order.order_id) for order in orders))

    def delete_order(self, order_id):
        """The order removed from the shop's orders table."""
        self._execute(sql.SQL("DELETE FROM {} WHERE {} = %s").format(sql.Identifier(ORDERS), sql.Identifier(ORDER_KEY)),
                      (order_id,))  # fmt: skip
        self.world.screen.note("order %d deleted from the shop's orders" % order_id)

    def copy_holds(self, *orders):
        """The copy of the orders already holds these orders, as the operator's table did before any delivery."""
        for order in orders:
            self._put(ORDER_COPY, order.row(with_change_column=True))

    def log_holds(self, *orders):
        """The log of the orders already holds a row for each of these orders."""
        for order in orders:
            row = order.row(with_change_column=True)
            statement = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(ORDER_LOG), sql.SQL(", ").join(map(sql.Identifier, row)),
                sql.SQL(", ").join(sql.Placeholder() * len(row)))  # fmt: skip
            self._execute(statement, list(row.values()))

    def forbid_reading(self, table):
        """The read user may no longer read the table."""
        self._execute(sql.SQL("REVOKE SELECT ON {} FROM {}").format(sql.Identifier(table),
                                                                    sql.Identifier(self.users["read"])))  # fmt: skip
        self.world.screen.note("the read user may not read %s" % table)

    def move_changes_back(self, days):
        """Every change the record of changes holds, as if it had been written `days` earlier: the record's own times
        move, as time passing would move them; nothing else changes."""
        statement = sql.SQL("UPDATE {} SET written_at = written_at - make_interval(days => %s)").format(
            sql.Identifier(CHANGE_TABLE))  # fmt: skip
        self._execute(statement, (days,))
        self.world.screen.note("the record of changes' times moved back %d days" % days)

    def run_statements(self, text, writes):
        """SQL statements a project ships, run as the server's administrator, as an operator runs them; the write user
        then let write the `writes` tables they made."""
        with self._admin(self.name) as shop:
            shop.execute(text)
            shop.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(
                sql.SQL(", ").join(map(sql.Identifier, writes)), sql.Identifier(self.users["write"])))  # fmt: skip

    # -- questions about what its tables hold ------------------------------------------

    def all_rows(self, table):
        """The rows of any table of the shop's, each a dict of its columns, in no order."""
        with self._admin(self.name) as shop, shop.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table))).fetchall()

    def query(self, text):
        """The rows of a query a project ships, run as the server's administrator, each a dict of its columns."""
        with self._admin(self.name) as shop, shop.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(text).fetchall()

    def rows(self, table):
        """The table's rows, each a dict of its columns, in the order of their order number."""
        statement = sql.SQL("SELECT * FROM {} ORDER BY {}").format(sql.Identifier(table), sql.Identifier(ORDER_KEY))
        with self._admin(self.name) as shop, shop.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(statement).fetchall()

    def change_records(self):
        """The rows of the record of changes."""
        with self._admin(self.name) as shop, shop.cursor(row_factory=dict_row) as cursor:
            return cursor.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(CHANGE_TABLE))).fetchall()
