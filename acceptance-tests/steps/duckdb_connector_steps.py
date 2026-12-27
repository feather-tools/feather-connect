"""Steps of the duckdb-connector capability: the shop's DuckDB file (pages/shop_file.py), written by the flow package
"shop-flows" through the connector package for DuckDB and MotherDuck, by key, by slice or appended, its
deliveries reversed, read back, and its connection "shop-file" tested (pages/duckdb_project.py).
Testing a connection is a step shared with the connections scenarios (connections_steps.py), and
what a dataset of orders holds, an event that names one, and a record of changes that was not created, are shared with the
postgres-connector's.

Every quoted value is a FileText: text with no quote in it. A clock time ("09:55") is a FileClock; how the
flow chose to write a delete, a FileDeletes."""

from datetime import timedelta

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import duckdb_project as dk
from pages import flow_runs as fr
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


register_type(FileText=_text, FileClock=_clock, FileDeletes=_deletes)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given == expected, "the suite's %s is %r, not %r" % (what, expected, given)


def _table(name):
    """The shop's file's table the words name, checked against the suite's."""
    assert name in (db.ORDER_COPY, db.ORDER_LOG), "the shop's file has no table %s" % name
    return name


# -- writing by key, deletes, slices, appends ----------------------------------------------


@given('the route "{route:FileText}" writes the dataset "{dataset:FileText}" into the table "{table:FileText}" of the '
       'shop\'s file by "{key:FileText}", which holds order {order:d} with the total {total:d}')  # fmt: skip
def step_route_writes_by_key(context, route, dataset, table, key, order, total):
    _is((route, dataset, _table(table), key), (pg.ORDER_COPY, pg.ORDERS, db.ORDER_COPY, db.ORDER_KEY), "route")
    project = context.duckdb_project
    project.shop.make()
    project.shop.copy_holds(Order(order, total=total))
    project.send_to_copy()


@when('a delivery of "{route:FileText}" sends the file order {first:d}, and order {second:d} with the total {total:d}')
def step_delivery_sends_two(context, route, first, second, total):
    project = context.duckdb_project
    _is(route, project.route, "route")
    project.shop.holds_orders(Order(first), Order(second, total=total, updated_at=db.changed_at("09:05")))
    project.run()


@then('the table "{table:FileText}" of the shop\'s file holds order {first:d}, and one row for order {second:d}, its '
      "total {total:d}")  # fmt: skip
def step_copy_holds_changed(context, table, first, second, total):
    shop = context.duckdb_project.shop
    _ok(shop.holds_only(_table(table), [first, second]))
    _ok(shop.holds_total(table, second, total))


@given('the route "{route:FileText}" writes into the table "{table:FileText}" of the shop\'s file, which holds the '
       "orders {first:d} and {second:d}, its deletes set to {deletes:FileDeletes}")  # fmt: skip
def step_route_with_deletes(context, route, table, first, second, deletes):
    _is((route, _table(table)), (pg.ORDER_COPY, db.ORDER_COPY), "route")
    project = context.duckdb_project
    project.shop.make()
    project.shop.holds_orders(Order(first), Order(second))
    project.declare_orders(cursor=None, delete_cap=pg.WHOLE_DELETE_CAP)
    chosen, column = deletes
    project.send_to_copy(deletes=chosen, soft_column=column)
    project.run()
    _ok(project.shop.holds_only(table, [first, second]))


@when('order {order:d} is deleted from the dataset "{dataset:FileText}", and the route delivers it to the file')
def step_order_deleted(context, order, dataset):
    _is(dataset, pg.ORDERS, "dataset")
    project = context.duckdb_project
    project.shop.delete_order(order)
    project.run()


@then('the table "{table:FileText}" of the shop\'s file holds order {order:d} only')
def step_table_holds_only(context, table, order):
    _ok(context.duckdb_project.shop.holds_only(_table(table), [order]))


@then('the table "{table:FileText}" of the shop\'s file still holds the orders {first:d} and {second:d}')
def step_table_still_holds(context, table, first, second):
    _ok(context.duckdb_project.shop.holds_only(_table(table), [first, second]))


@then('the table "{table:FileText}" of the shop\'s file holds order {order:d} with the time of the delivery in '
      '"{column:FileText}"')  # fmt: skip
def step_table_marks_delete(context, table, order, column):
    project = context.duckdb_project
    started, ended = project.delivered_between()
    margin = db.CLOCK_MARGIN
    _ok(project.shop.marked_between(_table(table), order, column, started - margin, ended + margin))


@given('the dataset "{dataset:FileText}" is sliced by store, and the table "{table:FileText}" of the shop\'s file holds '
       'the orders {first:d} and {second:d} of the store "{store:FileText}" and order {other:d} of the store '
       '"{other_store:FileText}"')  # fmt: skip
def step_sliced_by_store(context, dataset, table, first, second, store, other, other_store):
    _is((dataset, _table(table)), (pg.ORDERS, db.ORDER_COPY), "dataset and table")
    project = context.duckdb_project
    project.shop.make()
    project.shop.copy_holds(Order(first, store=store), Order(second, store=store), Order(other, store=other_store))
    project.shop.holds_orders(Order(other, store=other_store))  # the other store's order, as its slice reads it
    project.declare_orders_by_store((store, other_store))


@when('the route "{route:FileText}", which replaces slices, delivers to the file the slice "{store:FileText}" with the '
      "orders {first:d} and {second:d}")  # fmt: skip
def step_replaces_slice(context, route, store, first, second):
    _is(route, pg.ORDER_COPY, "route")
    project = context.duckdb_project
    project.shop.holds_orders(Order(first, store=store), Order(second, store=store))
    project.send_to_copy(pg.REPLACE_SLICE)
    project.run()


@then('the table "{table:FileText}" of the shop\'s file holds the orders {first:d} and {second:d} of the store '
      '"{store:FileText}", and order {other:d} of the store "{other_store:FileText}"')  # fmt: skip
def step_table_holds_slices(context, table, first, second, store, other, other_store):
    shop = context.duckdb_project.shop
    _ok(shop.holds_only(_table(table), [first, second, other]))
    stores = {order: shop.store_of(table, order) for order in (first, second, other)}
    wanted = {first: store, second: store, other: other_store}
    assert stores == wanted, "the file's %s holds the orders of the stores %r, not %r" % (table, stores, wanted)


@given('the route "{route:FileText}" appends the dataset "{dataset:FileText}" to the table "{table:FileText}" of the '
       "shop's file, which holds order {order:d} with the total {total:d}")  # fmt: skip
def step_route_appends(context, route, dataset, table, order, total):
    _is((route, dataset, _table(table)), (pg.ORDER_LOG, pg.ORDERS, db.ORDER_LOG), "route")
    project = context.duckdb_project
    project.shop.make()
    project.shop.log_holds(Order(order, total=total))
    project.send_to_log()


@when('a delivery of "{route:FileText}" sends the file order {order:d} with the total {total:d}')
def step_delivery_sends_one(context, route, order, total):
    project = context.duckdb_project
    _is(route, project.route, "route")
    project.shop.holds_orders(Order(order, total=total, updated_at=db.changed_at("09:05")))
    project.run()


@then('the table "{table:FileText}" of the shop\'s file holds two rows for order {order:d}, with the totals {first:d} '
      "and {second:d}")  # fmt: skip
def step_table_holds_two_rows(context, table, order, first, second):
    _ok(context.duckdb_project.shop.holds_totals(_table(table), order, [first, second]))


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


@given('a delivery of "{route:FileText}" to the shop\'s file changed the total of order {order:d} from {before:d} to '
       "{after:d} and added order {added:d}")  # fmt: skip
def step_delivery_changed_and_added(context, route, order, before, after, added):
    _is(route, pg.ORDER_COPY, "route")
    _changed_total(context.duckdb_project, order, before, after, added)


@given('a delivery of "{route:FileText}" to the shop\'s file changed the total of order {order:d} from {before:d} to '
       "{after:d}, {days:d} days ago")  # fmt: skip
def step_delivery_changed_days_ago(context, route, order, before, after, days):
    _is(route, pg.ORDER_COPY, "route")
    project = context.duckdb_project
    _changed_total(project, order, before, after)
    project.shop.move_changes_back(days)


@when('the operator reverses that delivery to the file, giving the reason "{reason:FileText}"')
def step_reverses(context, reason):
    context.duckdb_project.reverse_latest(reason)


@then('the table "{table:FileText}" of the shop\'s file holds order {order:d} with the total {total:d}, and no order '
      "{other:d}")  # fmt: skip
def step_table_holds_total_and_not(context, table, order, total, other):
    shop = context.duckdb_project.shop
    _ok(shop.holds_total(_table(table), order, total))
    assert other not in shop.order_ids(table), "the file's %s holds order %d: %r" % (table, other, shop.rows(table))


@then('the table "{table:FileText}" of the shop\'s file holds order {order:d} with the total {total:d}')
def step_table_holds_total(context, table, order, total):
    _ok(context.duckdb_project.shop.holds_total(_table(table), order, total))


@then("the reverse at the file fails, saying the record of changes no longer holds that delivery")
def step_reverse_fails(context):
    project = context.duckdb_project
    _ok(project.reverse_failed_saying(pg.NO_LONGER_HOLDS % project.reversed.id))


# -- reading the file back ------------------------------------------------------------------


@given('a delivery of "{route:FileText}" wrote the orders {first:d} and {second:d} into the table "{table:FileText}" of '
       "the shop's file")  # fmt: skip
def step_delivery_wrote(context, route, first, second, table):
    _is((route, _table(table)), (pg.ORDER_COPY, db.ORDER_COPY), "route")
    project = context.duckdb_project
    project.shop.make()
    project.shop.holds_orders(Order(first), Order(second, updated_at=db.changed_at("09:01")))
    project.send_to_copy()
    project.run()


@when('the developer declares the dataset "{dataset:FileText}" reading that table through "{connection:FileText}", '
      'keyed by "{key:FileText}", its changes found by "{change:FileText}", and the flow reads it')  # fmt: skip
def step_declares_reported_orders(context, dataset, connection, key, change):
    wanted = (dk.REPORTED_ORDERS, dk.CONNECTION, db.ORDER_KEY, db.CHANGE_COLUMN)
    _is((dataset, connection, key, change), wanted, "dataset")
    project = context.duckdb_project
    project.declare_reported_orders()
    project.read_into_memory(dataset)
    project.record_again()
    project.run()


@given('the dataset "{dataset:FileText}" has a look-back of {minutes:d} minutes, and its last read of the file stopped '
       "at orders changed at {clock:FileClock}")  # fmt: skip
def step_last_read_stopped(context, dataset, minutes, clock):
    _is(dataset, dk.REPORTED_ORDERS, "dataset")
    project = context.duckdb_project
    project.shop.make()
    last = db.changed_at(clock)
    project.shop.copy_holds(Order(1001, updated_at=last - timedelta(minutes=2 * minutes)), Order(1002, updated_at=last))
    project.declare_reported_orders(overlap=timedelta(minutes=minutes))
    project.read_into_memory(dataset)
    project.run()


@when("order {order:d} is written to the file after that read with the change time {clock:FileClock}, and the flow reads "
      "the file again")  # fmt: skip
def step_written_late(context, order, clock):
    project = context.duckdb_project
    project.shop.copy_holds(Order(order, updated_at=db.changed_at(clock)))
    project.run()


@given('the shop\'s file has the orders {first:d} of {first_total:d} and {second:d} of {second_total:d} in the store '
       '"{store:FileText}", and order {other:d} of {other_total:d} in the store "{other_store:FileText}"')  # fmt: skip
def step_orders_of_stores(context, first, first_total, second, second_total, store, other, other_total, other_store):
    shop = context.duckdb_project.shop
    shop.make()
    shop.copy_holds(Order(first, total=first_total, store=store), Order(second, total=second_total, store=store),
                    Order(other, total=other_total, store=other_store))  # fmt: skip


@when('the developer declares the dataset "{dataset:FileText}" reading the query of the total per store through '
      '"{connection:FileText}", keyed by "{key:FileText}", and the flow reads it')  # fmt: skip
def step_declares_store_totals(context, dataset, connection, key):
    _is((dataset, connection, key), (dk.STORE_TOTALS, dk.CONNECTION, db.STORE), "dataset")
    project = context.duckdb_project
    project.declare_store_totals()
    project.read_into_memory(dataset)
    project.run()


@then('the dataset "{dataset:FileText}" holds "{first:FileText}" with {first_total:d} and "{second:FileText}" with '
      "{second_total:d}")  # fmt: skip
def step_dataset_holds_totals(context, dataset, first, first_total, second, second_total):
    _is(dataset, dk.STORE_TOTALS, "dataset")
    held = context.duckdb_project.store_totals_stored()
    assert held == {first: first_total, second: second_total}, "the dataset %s holds %r" % (dataset, held)


# -- one row, by its key --------------------------------------------------------------------


@given('the dataset "{dataset:FileText}" is told of changes by events that only name the order, and reads each from the '
       'table "{table:FileText}" of the till\'s file')  # fmt: skip
def step_told_by_events(context, dataset, table):
    _is((dataset, table), (pg.ORDERS, db.ORDERS), "dataset")
    context.duckdb_project.shop.make()
    context.duckdb_project.declare_orders_named_by_events()


@given('the table "{table:FileText}" of the till\'s file holds order {order:d} with the total {total:d}')
def step_till_holds_total(context, table, order, total):
    _is(table, db.ORDERS, "table")
    context.duckdb_project.shop.holds_orders(Order(order, total=total))


@given('the dataset "{dataset:FileText}" holds order {order:d}, which was then removed from the till\'s file')
def step_held_then_removed(context, dataset, order):
    project = context.duckdb_project
    _is(dataset, pg.ORDERS, "dataset")
    project.shop.holds_orders(Order(order, total=60))
    project.tell_of(order)
    _ok(project.comes_to_hold_total(order, 60))
    project.shop.delete_order(order)


# -- a file that is busy, or not there -----------------------------------------------------


@given("a report program has the shop's file open")
def step_report_has_file_open(context):
    project = context.duckdb_project
    project.shop.make()
    project.send_to_copy()
    project.ensure_recorded()
    project.shop.open_report()


@when('a delivery of "{route:FileText}" sends the busy file order {order:d}')
def step_delivery_sends_busy(context, route, order):
    _is(route, pg.ORDER_COPY, "route")
    project = context.duckdb_project
    project.shop.holds_orders(Order(order))
    project.run_failing()


@then("the delivery is tried again later, saying the file is busy and which program holds it")
def step_delivery_waits(context):
    project = context.duckdb_project
    _ok(project.delivery_waits_for(project.shop.report.pid))


@then('once the report program has closed the file, the table "{table:FileText}" of the shop\'s file holds order '
      "{order:d}")  # fmt: skip
def step_written_once_closed(context, table, order):
    project = context.duckdb_project
    project.shop.close_report()
    [delivery] = project.wait_for_deliveries(0)
    assert delivery.state == fr.APPLIED, "the delivery was not applied: %r" % delivery
    _ok(project.shop.holds_only(_table(table), [order]))


@given("the shop's file is not on the worker's machine")
def step_no_file(context):
    context.duckdb_project.shop.make(with_file=False)


def _sends_failing(project, order):
    """A delivery of "order-copy" sends the order; its end is for the step that checks it."""
    project.send_to_copy()
    project.shop.holds_orders(Order(order))
    project.run_failing()


@when('a delivery of "{route:FileText}" sends the missing file order {order:d}')
def step_delivery_sends_missing(context, route, order):
    _is(route, pg.ORDER_COPY, "route")
    _sends_failing(context.duckdb_project, order)


@then("the delivery to the file fails, naming the file and the worker's machine")
def step_delivery_fails_no_file(context):
    project = context.duckdb_project
    _ok(project.delivery_failed_saying(project.missing_file_said()))


@then("there is still no file")
def step_still_no_file(context):
    path = context.duckdb_project.shop.path
    assert not path.exists(), "there is a file %s now" % path


# -- the record of changes, and the settings -------------------------------------------------


@when('a delivery of "{route:FileText}" sends the file order {order:d}')
def step_delivery_sends(context, route, order):
    _is(route, pg.ORDER_COPY, "route")
    _sends_failing(context.duckdb_project, order)


@then("the delivery to the file fails, saying the record of changes is missing and how to create it")
def step_delivery_fails_missing(context):
    _ok(context.duckdb_project.delivery_failed_saying(*dk.MISSING))


@then('the table "{table:FileText}" of the shop\'s file holds no order {order:d}')
def step_table_holds_no(context, table, order):
    shop = context.duckdb_project.shop
    assert order not in shop.order_ids(_table(table)), "the file's %s holds %r" % (table, shop.rows(table))


@given('both sides of "{connection:FileText}" are set to the shop\'s file, and its record of changes has been created')
def step_both_sides_set(context, connection):
    _is(connection, dk.CONNECTION, "connection")
    project = context.duckdb_project
    project.shop.make()
    project.send_to_copy()
    project.ensure_recorded()


@given('both sides of "{connection:FileText}" are set to the shop\'s file, and its record of changes has not been created')
def step_both_sides_without_change_table(context, connection):
    _is(connection, dk.CONNECTION, "connection")
    project = context.duckdb_project
    project.shop.make(with_change_table=False)
    project.send_to_copy()
    project.ensure_recorded()


@then('the test of the file says OK, with the operations "{first:FileText}", "{second:FileText}" and "{third:FileText}" '
      "checked without writing")  # fmt: skip
def step_test_ok_operations(context, first, second, third):
    _is((first, second, third), pg.OPERATIONS, "package's operations")
    commands = context.connections
    _ok(commands.test_said_ok_with({commands.operation_part(operation): cc.LINE_OK for operation in pg.OPERATIONS}))


@then("the record of changes in the shop's file is empty")
def step_change_table_empty(context):
    held = context.duckdb_project.shop.change_records()
    assert held == [], "the file's record of changes holds %r" % held


@given('both sides of "{connection:FileText}" name the MotherDuck database "{database:FileText}", and no access token '
       "is set")  # fmt: skip
def step_motherduck_without_token(context, connection, database):
    _is(connection, dk.CONNECTION, "connection")
    project = context.duckdb_project
    project.shop.make()
    project.motherduck = database
    project.send_to_copy()
    project.ensure_recorded()


@then("the lines for both sides say they failed, because MotherDuck needs an access token")
def step_sides_need_token(context):
    commands = context.connections
    for side in pg.SIDES:
        _ok(commands.line_failed_saying(commands.side_part(side), dk.NEEDS_TOKEN))
