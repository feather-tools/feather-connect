"""Steps of the postgres-connector capability: the shop's database (pages/shop_database.py), read by
the flow package "shop-flows" through the Postgres connector package and written back into, by key,
by slice or appended, its deliveries reversed, and its connection "shop-db" tested
(pages/postgres_project.py). Testing a connection is a step shared with the connections
scenarios (connections_steps.py), which hands "shop-db" to the same page object.

Every quoted value is a DbText: text with no quote in it. A clock time ("09:55") is a DbClock; how
the flow chose to write a delete, a DbDeletes; a connection's TLS mode as the words give it, a
DbTlsMode; what the read side's line says, a DbSideOutcome."""

from datetime import timedelta

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import postgres_project as pg
from pages import shop_database as db
from pages.shop_database import Order


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{2}:\d{2}")
def _clock(text):
    """A time of day on the scenarios' day: 09:55."""
    return text


@parse.with_pattern(r'remove the row|leave the row|mark it in "[^"]+"')
def _deletes(text):
    """How the flow chose to write a delete, as the words name it: (the route's deletes, its column or None)."""
    choice, _, column = text.partition(' "')
    return pg.DELETES[choice], column.rstrip('"') or None


@parse.with_pattern(r"not set|set to TLS without the check|set to none")
def _tls_mode(text):
    """A side's TLS mode as the words give it: the setting's value, None when it is not set."""
    return {"not set": None, "set to TLS without the check": pg.TLS_WITHOUT_CHECK, "set to none": pg.NO_TLS}[text]


@parse.with_pattern(r"it failed, because the database offers no TLS|it signed in")
def _side_outcome(text):
    """What a side's line says: whether it signed in."""
    return text == "it signed in"


register_type(DbText=_text, DbClock=_clock, DbDeletes=_deletes, DbTlsMode=_tls_mode, DbSideOutcome=_side_outcome)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given == expected, "the suite's %s is %r, not %r" % (what, expected, given)


def _table(name):
    """The shop's table the words name, checked against the suite's."""
    assert name in (db.ORDERS, db.ORDER_COPY, db.ORDER_LOG), "the shop's database has no table %s" % name
    return name


# -- reading a table, or a query ---------------------------------------------------------


@given("the shop's database has the orders {first:d} and {second:d}")
def step_shop_has_orders(context, first, second):
    shop = context.postgres_project.shop
    shop.make()
    shop.holds_orders(Order(first, updated_at=db.changed_at("09:00")), Order(second, updated_at=db.changed_at("09:01")))


@when('the developer declares the dataset "{dataset:DbText}" reading the table "{table:DbText}" through '
      '"{connection:DbText}", keyed by "{key:DbText}", its changes found by "{change:DbText}", and the flow reads it')  # fmt: skip
def step_declares_table_by_changes(context, dataset, table, connection, key, change):
    _is((dataset, table, connection, key), (pg.ORDERS, db.ORDERS, pg.CONNECTION, db.ORDER_KEY), "dataset")
    project = context.postgres_project
    project.declare_orders(cursor=change)
    project.read_into_memory()
    project.run()


@then('the dataset "{dataset:DbText}" holds the orders {first:d} and {second:d}')
def step_dataset_holds_orders(context, dataset, first, second):
    held = context.postgres_project.order_ids_stored(dataset)
    assert held == [first, second], "the dataset %s holds the orders %r" % (dataset, held)


@given('the dataset "{dataset:DbText}" has a look-back of {minutes:d} minutes, and its last read stopped at orders '
       "changed at {clock:DbClock}")  # fmt: skip
def step_last_read_stopped(context, dataset, minutes, clock):
    _is(dataset, pg.ORDERS, "dataset")
    project = context.postgres_project
    project.shop.make()
    last = db.changed_at(clock)
    project.shop.holds_orders(Order(1001, updated_at=last - timedelta(minutes=2 * minutes)), Order(1002, updated_at=last))
    project.declare_orders(overlap=timedelta(minutes=minutes))
    project.read_into_memory()
    project.run()


@when("order {order:d} is committed after that read with the change time {clock:DbClock}, and the flow reads it again")
def step_committed_late(context, order, clock):
    project = context.postgres_project
    project.shop.holds_orders(Order(order, updated_at=db.changed_at(clock)))
    project.run()


@then('the new version of "{dataset:DbText}" adds order {order:d}')
def step_new_version_adds(context, dataset, order):
    _is(dataset, context.postgres_project.latest_dataset, "dataset")
    added = context.postgres_project.order_ids_added()
    assert order in added, "the new version of %s adds the orders %r" % (dataset, added)


@given('the shop\'s table "{table:DbText}" has no change column, and holds the orders {first:d} and {second:d}')
def step_table_without_change_column(context, table, first, second):
    _is(_table(table), db.ORDERS, "table")
    shop = context.postgres_project.shop
    shop.make(with_change_column=False)
    shop.holds_orders(Order(first), Order(second))


@when('the developer declares the dataset "{dataset:DbText}" reading the whole table "{table:DbText}" through '
      '"{connection:DbText}", keyed by "{key:DbText}", and the flow reads it twice')  # fmt: skip
def step_declares_whole_table(context, dataset, table, connection, key):
    _is((dataset, table, connection, key), (pg.ORDERS, db.ORDERS, pg.CONNECTION, db.ORDER_KEY), "dataset")
    project = context.postgres_project
    project.declare_orders(cursor=None)
    project.read_into_memory()
    project.run()
    project.run()


@then('each read of "{dataset:DbText}" reads the orders {first:d} and {second:d}')
def step_each_read_reads(context, dataset, first, second):
    project = context.postgres_project
    counts = project.read_counts()
    assert counts == [2, 2], "the reads of %s read %r records" % (dataset, counts)
    held = sorted(set(project.order_ids_stored(dataset)))
    assert held == [first, second], "the dataset %s holds the orders %r" % (dataset, held)


@given("the shop's database has order {paid:d} paid and order {waiting:d} waiting for payment")
def step_paid_and_waiting(context, paid, waiting):
    shop = context.postgres_project.shop
    shop.make()
    shop.holds_orders(Order(paid, status=db.PAID), Order(waiting, status=db.WAITING_FOR_PAYMENT))


@when('the developer declares the dataset "{dataset:DbText}" reading the query of the orders that are paid through '
      '"{connection:DbText}", keyed by "{key:DbText}", and the flow reads it')  # fmt: skip
def step_declares_query(context, dataset, connection, key):
    _is((dataset, connection, key), (pg.PAID_ORDERS, pg.CONNECTION, db.ORDER_KEY), "dataset")
    project = context.postgres_project
    project.declare_paid_orders()
    project.read_into_memory(pg.PAID_ORDERS)
    project.run()


@then('the dataset "{dataset:DbText}" holds order {order:d} only')
def step_dataset_holds_only(context, dataset, order):
    held = context.postgres_project.order_ids_stored(dataset)
    assert held == [order], "the dataset %s holds the orders %r" % (dataset, held)
