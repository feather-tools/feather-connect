"""Steps of the flow-testing capability: a developer's tests of a flow, and the
connector kit's checks, written with the flow library's test kit and run with
pytest (pages/flow_tests.py).

Every quoted value is a Code: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages.flow_tests import AT_TIMES, LOST_AFTER


@parse.with_pattern(r'[^"]+')
def _code(text):
    return text


@parse.with_pattern(r"\d+(?:\.\d+)?")
def _total(text):
    return text  # kept as written: 12.50 is compared as the destination got it


register_type(Code=_code, Total=_total)

_SHARES = {"half": 0.5, "a fifth": 0.2, "all": 1.0}


def _ok(problem):
    assert problem is None, problem


# -- Given -----------------------------------------------------------------


@given('the developer\'s test gives the flow "{flow:Code}" the orders {first:d} and {second:d} from memory, sent to '
       'the destination "{destination:Code}"')  # fmt: skip
def step_gives_orders(context, flow, first, second, destination):
    context.flow_tests.gives_orders(flow, [first, second], destination)


@given('the developer\'s test gives the flow "{flow:Code}" the orders {first:d} and {second:d} from memory, read whole '
       'each time and deleting up to {share} of them without approval, sent to the destination "{destination:Code}"')  # fmt: skip
def step_gives_orders_read_whole(context, flow, first, second, share, destination):
    context.flow_tests.gives_orders(flow, [first, second], destination, whole=True, delete_cap=_SHARES[share])


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} with a total of {total:Total} from '
       'memory, sent to the destinations "{first:Code}" and "{second:Code}"')  # fmt: skip
def step_gives_order_with_total(context, flow, order, total, first, second):
    pages = context.flow_tests
    pages.gives_orders(flow, [pages.an_order(order, total=total)], [first, second])


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} with a total of {total:Total} and the '
       'test order {test:d} from memory, sent to the destinations "{first:Code}" and "{second:Code}"')  # fmt: skip
def step_gives_order_and_test_order(context, flow, order, total, test, first, second):
    pages = context.flow_tests
    pages.gives_orders(flow, [pages.an_order(order, total=total), pages.an_order(test, test=True)], [first, second])


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} with the items "{first:Code}" and '
       '"{second:Code}" from memory, sent to the destination "{destination:Code}"')  # fmt: skip
def step_gives_order_with_items(context, flow, order, first, second, destination):
    pages = context.flow_tests
    pages.gives_orders(flow, [pages.an_order(order, items=[first, second])], destination)


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} with the items "{first:Code}" and '
       '"{second:Code}" from memory, read whole each time and deleting up to {share} of them without approval, sent to '
       'the destination "{destination:Code}"')  # fmt: skip
def step_gives_order_with_items_read_whole(context, flow, order, first, second, share, destination):
    pages = context.flow_tests
    order_given = pages.an_order(order, items=[first, second])
    pages.gives_orders(flow, [order_given], destination, whole=True, delete_cap=_SHARES[share])


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} of customer {customer:d} from memory, '
       'read whole each time and deleting up to {share} of them without approval, sent to the destination '
       '"{destination:Code}"')  # fmt: skip
def step_gives_customer_order_read_whole(context, flow, order, customer, share, destination):
    pages = context.flow_tests
    order_given = pages.an_order(order, customer=customer)
    pages.gives_orders(flow, [order_given], destination, whole=True, delete_cap=_SHARES[share])


@given('the developer\'s test gives the flow "{flow:Code}" the orders {first:d} with a total of {first_total:Total} '
       'and {second:d} with a total of {second_total:Total} from memory, sent to the destination '
       '"{destination:Code}"')  # fmt: skip
def step_gives_orders_with_totals(context, flow, first, first_total, second, second_total, destination):
    pages = context.flow_tests
    orders = [pages.an_order(first, total=first_total), pages.an_order(second, total=second_total)]
    pages.gives_orders(flow, orders, destination)


@given('the developer\'s test gives the flow "{flow:Code}" the order {order:d} of customer {customer:d} from memory, '
       'sent to the destination "{destination:Code}"')  # fmt: skip
def step_gives_customer_order(context, flow, order, customer, destination):
    pages = context.flow_tests
    pages.gives_orders(flow, [pages.an_order(order, customer=customer)], destination)


@given('the dataset "{dataset:Code}" holds customer {customer:d} named "{name:Code}"')
def step_dataset_holds_customer(context, dataset, customer, name):
    context.flow_tests.dataset_holds_customer(dataset, customer, name)


@given('the route "{route:Code}" rounds every total in a block to whole numbers, as a table')
def step_route_rounds_as_table(context, route):
    context.flow_tests.route_rounds_totals_as_table(route)


@given('the route "{route:Code}" adds the customer\'s name to each order')
def step_route_adds_customer_name(context, route):
    context.flow_tests.route_adds_customer_name(route)


@given('the route "{route:Code}" turns each order\'s total into cents')
def step_route_to_cents(context, route):
    context.flow_tests.route_turns_total_into_cents(route)


@given('the route "{route:Code}" leaves out test orders')
def step_route_leaves_out_test_orders(context, route):
    context.flow_tests.route_leaves_out_test_orders(route)


@given('the route "{route:Code}" splits each order into one line per item')
def step_route_splits_per_item(context, route):
    context.flow_tests.route_splits_per_item(route)


@given('the route "{route:Code}" splits each order into one line per item, and leaves out every delete')
def step_route_splits_without_deletes(context, route):
    context.flow_tests.route_splits_per_item_without_deletes(route)


@given('the route "{route:Code}" splits each order into one line per item, and deletes cancelled orders')
def step_route_splits_deletes_cancelled(context, route):
    context.flow_tests.route_splits_per_item_deleting_cancelled(route)


@given('the route "{route:Code}" splits every order into one line per item, deletes included')
def step_route_splits_deletes_too(context, route):
    context.flow_tests.route_splits_per_item_deletes_too(route)


@given('the route "{route:Code}" sends each order under the key "{key:Code}", made from its customer and number')
def step_route_made_key(context, route, key):
    context.flow_tests.route_sends_under_made_key(route)  # the key is "<customer>-<order>"; the Then checks it


@given("the test has run the flow once")
def step_has_run(context):
    context.flow_tests.has_run()


@given('"{destination:Code}" refuses order {order:d}, because "{reason:Code}"')
def step_refuses(context, destination, order, reason):
    context.flow_tests.refuses(order, reason)


@given('"{destination:Code}" asks twice to try again in {minutes:d} minutes')
def step_asks_twice(context, destination, minutes):
    context.flow_tests.asks_to_try_again(2, minutes)


@given('"{destination:Code}" fails for good, because "{reason:Code}"')
def step_fails_for_good(context, destination, reason):
    context.flow_tests.fails_for_good(reason)


@given('the developer\'s destination "{destination:Code}" adds a new copy of a record each time it is sent one')
def step_adds_copies(context, destination):
    context.flow_tests.destination_adds_copies(destination, adds_copies=True)


@given('the developer\'s destination "{destination:Code}" updates each record by its key')
def step_updates_by_key(context, destination):
    context.flow_tests.destination_adds_copies(destination, adds_copies=False)


@given('the developer\'s source "{source:Code}" gives the orders {first:d}, {second:d} and {third:d} one at a time, '
       "and skips one order when it resumes")  # fmt: skip
def step_source_skips(context, source, first, second, third):
    context.flow_tests.source_gives([first, second, third], skips_one=True)


@given('the developer\'s source "{source:Code}" gives the orders {first:d}, {second:d} and {third:d} one at a time')
def step_source_resumes(context, source, first, second, third):
    context.flow_tests.source_gives([first, second, third], skips_one=False)


# -- When ------------------------------------------------------------------


@when("the test runs the flow")
def step_runs(context):
    context.flow_tests.runs()


@when("the total of order {order:d} changes and the test runs the flow again")
def step_total_changes(context, order):
    context.flow_tests.changes_total(order)
    context.flow_tests.runs()


@when('the item "{item:Code}" is removed from order {order:d} and the test runs the flow again')
def step_item_removed(context, item, order):
    context.flow_tests.removes_item(order, item)
    context.flow_tests.runs()


@when("order {order:d} is marked as a test order and the test runs the flow again")
def step_marked_test(context, order):
    context.flow_tests.changes_order(order, is_test=True)
    context.flow_tests.runs()


@when("order {order:d} is cancelled and the test runs the flow again")
def step_cancelled(context, order):
    context.flow_tests.changes_order(order, cancelled=True)
    context.flow_tests.runs()


@when("order {order:d} is gone from the source and the test runs the flow again")
def step_gone(context, order):
    context.flow_tests.gone_from_source(order)
    context.flow_tests.runs()


@when("the connector kit crashes it halfway through writing orders {first:d} and {second:d}, then sends them again")
def step_kit_crashes(context, first, second):
    context.flow_tests.kit_resends("check_resend_after_crash", [first, second])


@when("the connector kit has it write order {first:d} and then ask to try again, then sends orders {again:d} and "
      "{second:d} again")  # fmt: skip
def step_kit_retries(context, first, again, second):
    context.flow_tests.kit_resends("check_resend_after_retry", [first, second])


@when("the connector kit resumes it from each position it gave")
def step_kit_resumes(context):
    context.flow_tests.kit_resumes()


# -- Then ------------------------------------------------------------------


@then('"{destination:Code}" received orders {first:d} and {second:d}')
def step_received_both(context, destination, first, second):
    _ok(context.flow_tests.received(destination, [("upsert", first), ("upsert", second)]))


@then('"{destination:Code}" received order {order:d} only')
def step_received_only(context, destination, order):
    _ok(context.flow_tests.received(destination, [("upsert", order)]))


@then('"{destination:Code}" received order {order:d} with a total of {total:Total}')
def step_received_total(context, destination, order, total):
    _ok(context.flow_tests.received_total(destination, order, total))


@then('"{destination:Code}" received order {first:d} with a total of {first_total:Total} and order {second:d} with a '
      'total of {second_total:Total}')  # fmt: skip
def step_received_two_totals(context, destination, first, first_total, second, second_total):
    _ok(context.flow_tests.received_total(destination, first, first_total))
    _ok(context.flow_tests.received_total(destination, second, second_total))


@then('"{destination:Code}" received order {order:d} with the customer name "{name:Code}"')
def step_received_customer_name(context, destination, order, name):
    """The developer's test's destination, or, when the scenario recorded a project for the real engine
    (route-transforms' pinned lookups), what that route's destination holds."""
    if context.delivery_project.is_recorded():
        _ok(context.delivery_project.received_customer_name(destination, order, name))
    else:
        _ok(context.flow_tests.received_customer_name(destination, order, name))


@then('"{destination:Code}" received the lines "{first:Code}" and "{second:Code}", each with its own id')
def step_received_lines(context, destination, first, second):
    _ok(context.flow_tests.received_lines(destination, [first, second]))


@then('"{destination:Code}" received a delete of order {order:d}')
def step_received_delete(context, destination, order):
    _ok(context.flow_tests.received(destination, [("delete", order)]))


@then('"{destination:Code}" received a delete of the line "{line:Code}"')
def step_received_line_delete(context, destination, line):
    _ok(context.flow_tests.received_line_deletes(destination, [line]))


@then('"{destination:Code}" received a delete of the lines "{first:Code}" and "{second:Code}"')
def step_received_lines_deletes(context, destination, first, second):
    _ok(context.flow_tests.received_line_deletes(destination, [first, second]))


@then('"{destination:Code}" received no delete')
def step_received_no_delete(context, destination):
    _ok(context.flow_tests.received_no_delete(destination))


@then('order {order:d} is still at "{destination:Code}"')
def step_order_still_at(context, order, destination):
    _ok(context.flow_tests.still_holds_order(destination, order))


@then('the line "{line:Code}" is still at "{destination:Code}"')
def step_line_still_at(context, line, destination):
    _ok(context.flow_tests.still_holds_line(destination, line))


@then('"{destination:Code}" received a delete of "{key:Code}"')
def step_received_made_key_delete(context, destination, key):
    _ok(context.flow_tests.received_delete_of_made_key(destination, key))


@then('"{destination:Code}" received nothing')
def step_received_nothing(context, destination):
    _ok(context.flow_tests.received(destination, []))


@then('the delete of order {order:d} waits for approval on "{destination:Code}"')
def step_delete_held(context, order, destination):
    _ok(context.flow_tests.holds([(order, "delete")]))


@then('order {order:d} is set aside on "{destination:Code}", because "{reason:Code}"')
def step_set_aside(context, order, destination, reason):
    _ok(context.flow_tests.set_aside(order, reason))


@then("the ledger shows three attempts, each sending order {order:d} with the same idempotency key")
def step_three_attempts(context, order):
    _ok(context.flow_tests.attempts_with_one_key(order, 3))


@then("the test's clock moved on {minutes:d} minutes, with no real wait")
def step_clock_moved(context, minutes):
    _ok(context.flow_tests.clock_moved(minutes))


@then('the delivery to "{destination:Code}" failed, because "{reason:Code}"')
def step_delivery_failed(context, destination, reason):
    _ok(context.flow_tests.delivery_failed(reason))


@then('the check fails, saying order {order:d} is at "{destination:Code}" {times:d} times')
def step_check_fails_copies(context, order, destination, times):
    _ok(context.flow_tests.check_failed_saying(AT_TIMES % (order, destination, times)))


@then("the check fails, saying order {lost:d} is lost when the read resumes after order {after:d}")
def step_check_fails_lost(context, lost, after):
    _ok(context.flow_tests.check_failed_saying(LOST_AFTER % (lost, after)))


@then("the check passes")
def step_check_passes(context):
    _ok(context.flow_tests.check_passed())
