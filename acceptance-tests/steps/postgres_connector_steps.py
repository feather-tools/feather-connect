"""Steps of the postgres-connector capability: the shop's database (pages/shop_database.py), read by
the flow package "shop-flows" through the Postgres connector package and written back into, by key,
by slice or appended, its deliveries reversed, and its connection "shop-db" tested
(pages/postgres_project.py). Testing a connection is a step shared with the connections
scenarios (connections_steps.py), which hands "shop-db" to the same page object. The steps that say what
a dataset holds, that an event names an order, and that a record of changes was not created serve the
duckdb-connector scenarios too.

Four step texts are shared with the http-connector scenarios, whose own dataset "orders" is read from a
web API: they go to pages/http_project.py when the scenario is about it (`_reads_orders`).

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


def _reads_orders(context):
    """The page object whose dataset "orders" the scenario is about: the web API's, the shop file's, or the shop database's."""
    for project in (context.http_project, context.duckdb_project):
        if project.in_use:
            return project
    return context.postgres_project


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
    held = _reads_orders(context).order_ids_stored(dataset)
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
    project = _reads_orders(context)
    _is(dataset, project.latest_dataset, "dataset")
    added = project.order_ids_added()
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
    held = _reads_orders(context).order_ids_stored(dataset)
    assert held == [order], "the dataset %s holds the orders %r" % (dataset, held)


# -- one row, by its key --------------------------------------------------------------------


@given('the dataset "{dataset:DbText}" is told of changes by events that only name the order, and reads each from the '
       'shop\'s table "{table:DbText}"')  # fmt: skip
def step_told_by_events(context, dataset, table):
    _is((dataset, _table(table)), (pg.ORDERS, db.ORDERS), "dataset")
    context.postgres_project.shop.make()
    context.postgres_project.declare_orders_named_by_events()


@given('the shop\'s table "{table:DbText}" holds order {order:d} with the total {total:d}')
def step_table_holds_total(context, table, order, total):
    _is(_table(table), db.ORDERS, "table")
    context.postgres_project.shop.holds_orders(Order(order, total=total))


@given('the dataset "{dataset:DbText}" holds order {order:d}, which was then removed from the shop\'s table')
def step_held_then_removed(context, dataset, order):
    project = context.postgres_project
    _is(dataset, pg.ORDERS, "dataset")
    project.shop.holds_orders(Order(order, total=60))
    project.tell_of(order)
    _ok(project.comes_to_hold_total(order, 60))
    project.shop.delete_order(order)


@when("an event names order {order:d}")
def step_event_names(context, order):
    _reads_orders(context).tell_of(order)


@then('the dataset "{dataset:DbText}" comes to hold order {order:d} with the total {total:d}')
def step_comes_to_hold_total(context, dataset, order, total):
    _is(dataset, pg.ORDERS, "dataset")
    _ok(_reads_orders(context).comes_to_hold_total(order, total))


@then('order {order:d} comes to be deleted from the dataset "{dataset:DbText}"')
def step_comes_to_be_deleted(context, order, dataset):
    _is(dataset, pg.ORDERS, "dataset")
    _ok(_reads_orders(context).comes_to_delete_one())  # the dataset only ever held this one


# -- writing by key, deletes, slices, appends ----------------------------------------------


@given('the route "{route:DbText}" writes the dataset "{dataset:DbText}" into the shop\'s table "{table:DbText}" by '
       '"{key:DbText}", which holds order {order:d} with the total {total:d}')  # fmt: skip
def step_route_writes_by_key(context, route, dataset, table, key, order, total):
    _is((route, dataset, _table(table), key), (pg.ORDER_COPY, pg.ORDERS, db.ORDER_COPY, db.ORDER_KEY), "route")
    project = context.postgres_project
    project.shop.make()
    project.shop.copy_holds(Order(order, total=total))
    project.send_to_copy()


@when('a delivery of "{route:DbText}" sends order {first:d}, and order {second:d} with the total {total:d}')
def step_delivery_sends_two(context, route, first, second, total):
    project = context.postgres_project
    _is(route, project.route, "route")
    project.shop.holds_orders(Order(first), Order(second, total=total, updated_at=db.changed_at("09:05")))
    project.run()


@then('the shop\'s table "{table:DbText}" holds order {first:d}, and one row for order {second:d}, its total {total:d}')
def step_copy_holds_changed(context, table, first, second, total):
    shop = context.postgres_project.shop
    _ok(shop.holds_only(_table(table), [first, second]))
    _ok(shop.holds_total(table, second, total))


@given('the route "{route:DbText}" writes into the shop\'s table "{table:DbText}", which holds the orders {first:d} and '
       "{second:d}, its deletes set to {deletes:DbDeletes}")  # fmt: skip
def step_route_with_deletes(context, route, table, first, second, deletes):
    _is((route, _table(table)), (pg.ORDER_COPY, db.ORDER_COPY), "route")
    project = context.postgres_project
    project.shop.make()
    project.shop.holds_orders(Order(first), Order(second))
    project.declare_orders(cursor=None, delete_cap=pg.WHOLE_DELETE_CAP)
    chosen, column = deletes
    project.send_to_copy(deletes=chosen, soft_column=column)
    project.run()
    _ok(project.shop.holds_only(table, [first, second]))


@when('order {order:d} is deleted from the dataset "{dataset:DbText}", and the route delivers it')
def step_order_deleted(context, order, dataset):
    _is(dataset, pg.ORDERS, "dataset")
    project = context.postgres_project
    project.shop.delete_order(order)
    project.run()


@then('the shop\'s table "{table:DbText}" holds order {order:d} only')
def step_table_holds_only(context, table, order):
    _ok(context.postgres_project.shop.holds_only(_table(table), [order]))


@then('the shop\'s table "{table:DbText}" still holds the orders {first:d} and {second:d}')
def step_table_still_holds(context, table, first, second):
    _ok(context.postgres_project.shop.holds_only(_table(table), [first, second]))


@then('the shop\'s table "{table:DbText}" holds order {order:d} with the time of the delivery in "{column:DbText}"')
def step_table_marks_delete(context, table, order, column):
    project = context.postgres_project
    started, ended = project.delivered_between()
    margin = db.CLOCK_MARGIN
    _ok(project.shop.marked_between(_table(table), order, column, started - margin, ended + margin))


@given('the dataset "{dataset:DbText}" is sliced by store, and the shop\'s table "{table:DbText}" holds the orders '
       '{first:d} and {second:d} of the store "{store:DbText}" and order {other:d} of the store "{other_store:DbText}"')  # fmt: skip
def step_sliced_by_store(context, dataset, table, first, second, store, other, other_store):
    _is((dataset, _table(table)), (pg.ORDERS, db.ORDER_COPY), "dataset and table")
    project = context.postgres_project
    project.shop.make()
    project.shop.copy_holds(Order(first, store=store), Order(second, store=store), Order(other, store=other_store))
    project.shop.holds_orders(Order(other, store=other_store))  # the other store's order, as its slice reads it
    project.declare_orders_by_store((store, other_store))


@when('the route "{route:DbText}", which replaces slices, delivers the slice "{store:DbText}" with the orders {first:d} '
      "and {second:d}")  # fmt: skip
def step_replaces_slice(context, route, store, first, second):
    _is(route, pg.ORDER_COPY, "route")
    project = context.postgres_project
    project.shop.holds_orders(Order(first, store=store), Order(second, store=store))
    project.send_to_copy(pg.REPLACE_SLICE)
    project.run()


@then('the shop\'s table "{table:DbText}" holds the orders {first:d} and {second:d} of the store "{store:DbText}", and '
      'order {other:d} of the store "{other_store:DbText}"')  # fmt: skip
def step_table_holds_slices(context, table, first, second, store, other, other_store):
    shop = context.postgres_project.shop
    _ok(shop.holds_only(_table(table), [first, second, other]))
    stores = {order: shop.store_of(table, order) for order in (first, second, other)}
    wanted = {first: store, second: store, other: other_store}
    assert stores == wanted, "the shop's %s holds the orders of the stores %r, not %r" % (table, stores, wanted)


@given('the route "{route:DbText}" appends the dataset "{dataset:DbText}" to the shop\'s table "{table:DbText}", which '
       "holds order {order:d} with the total {total:d}")  # fmt: skip
def step_route_appends(context, route, dataset, table, order, total):
    _is((route, dataset, _table(table)), (pg.ORDER_LOG, pg.ORDERS, db.ORDER_LOG), "route")
    project = context.postgres_project
    project.shop.make()
    project.shop.log_holds(Order(order, total=total))
    project.send_to_log()


@when('a delivery of "{route:DbText}" sends order {order:d} with the total {total:d}')
def step_delivery_sends_one(context, route, order, total):
    project = context.postgres_project
    _is(route, project.route, "route")
    project.shop.holds_orders(Order(order, total=total, updated_at=db.changed_at("09:05")))
    project.run()


@then('the shop\'s table "{table:DbText}" holds two rows for order {order:d}, with the totals {first:d} and {second:d}')
def step_table_holds_two_rows(context, table, order, first, second):
    _ok(context.postgres_project.shop.holds_totals(_table(table), order, [first, second]))


# -- reversing a delivery -------------------------------------------------------------------


def _changed_total(project, order, before, after, added=None):
    """As setup: a delivery of "order-copy" wrote the order with the total `before`, and the next changed it to
    `after` (and added the order `added`, when given)."""
    project.shop.make()
    project.send_to_copy()
    project.shop.holds_orders(Order(order, total=before, updated_at=db.changed_at("09:00")))
    project.run()
    changed = [Order(order, total=after, updated_at=db.changed_at("09:10"))]
    if added is not None:
        changed.append(Order(added, updated_at=db.changed_at("09:11")))
    project.shop.holds_orders(*changed)
    project.run()


@given('a delivery of "{route:DbText}" changed the total of order {order:d} from {before:d} to {after:d} and added '
       "order {added:d}")  # fmt: skip
def step_delivery_changed_and_added(context, route, order, before, after, added):
    _is(route, pg.ORDER_COPY, "route")
    _changed_total(context.postgres_project, order, before, after, added)


@given('a delivery of "{route:DbText}" changed the total of order {order:d} from {before:d} to {after:d}, {days:d} '
       "days ago")  # fmt: skip
def step_delivery_changed_days_ago(context, route, order, before, after, days):
    _is(route, pg.ORDER_COPY, "route")
    project = context.postgres_project
    _changed_total(project, order, before, after)
    project.shop.move_changes_back(days)


@when('the operator reverses that delivery, giving the reason "{reason:DbText}"')
def step_reverses(context, reason):
    context.postgres_project.reverse_latest(reason)


@then('the shop\'s table "{table:DbText}" holds order {order:d} with the total {total:d}, and no order {other:d}')
def step_table_holds_total_and_not(context, table, order, total, other):
    shop = context.postgres_project.shop
    _ok(shop.holds_total(_table(table), order, total))
    assert other not in shop.order_ids(table), "the shop's %s holds order %d: %r" % (table, other, shop.rows(table))


@then('the shop\'s table "{table:DbText}" holds order {order:d} with the total {total:d}')
def step_table_holds_total(context, table, order, total):
    _ok(context.postgres_project.shop.holds_total(_table(table), order, total))


@then("the reverse fails, saying the record of changes no longer holds that delivery")
def step_reverse_fails(context):
    project = context.postgres_project
    _ok(project.reverse_failed_saying(pg.NO_LONGER_HOLDS % project.reversed.id))


# -- the record of changes ------------------------------------------------------------------


@given('the record of changes of "{connection:DbText}" has not been created')
def step_change_table_not_created(context, connection):
    project = next((each for each in (context.postgres_project, context.duckdb_project) if each.is_connection(connection)), None)
    assert project is not None, "the suite has no connection %s with a record of changes" % connection
    project.shop.make(with_change_table=False)


@when('a delivery of "{route:DbText}" sends order {order:d}')
def step_delivery_sends(context, route, order):
    _is(route, pg.ORDER_COPY, "route")
    project = context.postgres_project
    project.send_to_copy()
    project.shop.holds_orders(Order(order))
    project.run_failing()


@then("the delivery fails, saying the record of changes is missing and how to create it")
def step_delivery_fails_missing(context):
    _ok(context.postgres_project.delivery_failed_saying(*pg.MISSING))


@then('the shop\'s table "{table:DbText}" holds no order {order:d}')
def step_table_holds_no(context, table, order):
    shop = context.postgres_project.shop
    assert order not in shop.order_ids(_table(table)), "the shop's %s holds %r" % (table, shop.rows(table))


@given('both sides of "{connection:DbText}" have been set with users the shop\'s database accepts, and its record of '
       "changes has been created")  # fmt: skip
def step_both_sides_with_change_table(context, connection):
    _is(connection, pg.CONNECTION, "connection")
    project = context.postgres_project
    project.shop.make()
    project.send_to_copy()
    project.ensure_recorded()


@given('both sides of "{connection:DbText}" have been set, and its record of changes has not been created')
def step_both_sides_without_change_table(context, connection):
    _is(connection, pg.CONNECTION, "connection")
    project = context.postgres_project
    project.shop.make(with_change_table=False)
    project.send_to_copy()
    project.ensure_recorded()


@then('the test says OK, with the operations "{first:DbText}", "{second:DbText}" and "{third:DbText}" checked without '
      "writing")  # fmt: skip
def step_test_ok_operations(context, first, second, third):
    _is((first, second, third), pg.OPERATIONS, "Postgres package's operations")
    commands = context.connections
    _ok(commands.test_said_ok_with({commands.operation_part(operation): cc.LINE_OK for operation in pg.OPERATIONS}))


@then("the shop's record of changes is empty")
def step_change_table_empty(context):
    held = context.postgres_project.shop.change_records()
    assert held == [], "the shop's record of changes holds %r" % held


@then('the line for the operation "{operation:DbText}" says it failed, because the record of changes is missing, and '
      "how to create it")  # fmt: skip
def step_operation_line_missing(context, operation):
    commands = context.connections
    _ok(commands.line_says(commands.operation_part(operation), cc.FAILED, "%s: %s" % _reads_orders(context).missing))


# -- TLS, and a right the read side lacks --------------------------------------------------


@given('the shop\'s database offers no TLS, and the TLS mode of both sides of "{connection:DbText}" is '
       "{mode:DbTlsMode}")  # fmt: skip
def step_tls_mode(context, connection, mode):
    _is(connection, pg.CONNECTION, "connection")
    project = context.postgres_project
    project.shop.make()
    project.tls_mode = mode
    project.declare_orders()
    project.read_into_memory()
    project.ensure_recorded()


@then("the line for the read side says {signed_in:DbSideOutcome}")
def step_read_side_line(context, signed_in):
    commands = context.connections
    part = commands.side_part("read")
    if signed_in:
        _ok(commands.line_outcome(part, cc.LINE_OK))
    else:
        _ok(commands.line_failed_saying(part, pg.OFFERS_NO_TLS))


@given('the read side\'s user of "{connection:DbText}" may not read the shop\'s table "{table:DbText}"')
def step_read_user_may_not_read(context, connection, table):
    _is(connection, pg.CONNECTION, "connection")
    project = context.postgres_project
    project.shop.make()
    project.shop.holds_orders(Order(1001))
    project.shop.forbid_reading(_table(table))
    project.declare_orders()
    project.read_into_memory()


@when('the flow reads the dataset "{dataset:DbText}"')
def step_flow_reads(context, dataset):
    project = _reads_orders(context)
    _is(dataset, project.latest_dataset, "dataset")
    project.run_failing()


@then('the read fails, saying the read side may not read the table "{table:DbText}"')
def step_read_fails(context, table):
    _ok(context.postgres_project.read_failed_saying(pg.MAY_NOT_READ % table))
