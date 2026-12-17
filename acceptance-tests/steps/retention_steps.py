"""Steps of the stored-data capability added by events-and-readiness: a row
turning up late inside the look-back, read by a worker (HC-04), and retention:
records, events, answers and task log lines expiring once their keeping time
has passed (pages/retention.py, with the projects and engine of
pages/events_project.py and pages/scenario_engine.py).

Every quoted value is a Name: text with no quote in it."""

from datetime import UTC, datetime, timedelta

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp
from pages import event_commands as ec
from pages import events_project as ep
from pages import retention as rt
from pages.data_commands import day_of

WITHIN_A_ROUTE_S = 60  # a seal, then a worker's delivery
# The orders' change times, before now: order 1003 turns up later with a time between the two.
CHANGED_MINUTES_AGO = {1001: 30, 1002: 10}
LATE_MINUTES_AGO = 20


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{1,2} [A-Z][a-z]{2} \d{4}")
def _day(text):
    """A day as a scenario writes it: '18 Oct 2026'."""
    return day_of(text)


@parse.with_pattern(r"\d+(?:, \d+)*(?: and \d+)?")
def _ids(text):
    """Orders as a scenario writes them: '1001, 1002 and 1003'."""
    return [int(number) for number in text.replace(" and ", ", ").split(", ")]


register_type(Name=_name, Day=_day, OrderIds=_ids)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _project(context):
    return context.events_project


def _changed(minutes_ago):
    return (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()


def _read_by_worker(context):
    """A run of the orders' flow, queued and run by the scenario's worker: its id, once it succeeded."""
    run_id = context.scenario_engine.queue_run(dp.ORDERS_FLOW)
    _ok(context.scenario_engine.run_succeeded(run_id))
    return run_id


# -- a row turning up late (HC-04) ------------------------------------------------------


@given('a dataset of orders read by their change time, with a look-back of {hours:d} hour, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_orders_by_change_time(context, hours, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)
    _project(context).give_orders(ep.BY_CHANGE_TIME, look_back_hours=hours)


@given("the user has read orders {ids:OrderIds}, and they reached the warehouse")
def step_read_by_change_time(context, ids):
    for order_id in ids:
        _project(context).shop_holds(order_id, status="new", changed_at=_changed(CHANGED_MINUTES_AGO[order_id]))
    _read_by_worker(context)
    _ok(_project(context).holds_keys_within(ids, WITHIN_A_ROUTE_S))


@when("order {order_id:d} becomes visible with a change time before order {other:d}'s, and the user reads the orders "
      "again")  # fmt: skip
def step_late_row_read(context, order_id, other):
    assert LATE_MINUTES_AGO > CHANGED_MINUTES_AGO[other], "the late order must have changed before order %d" % other
    _project(context).shop_holds(order_id, status="new", changed_at=_changed(LATE_MINUTES_AGO))
    _read_by_worker(context)


@then("the warehouse holds order {order_id:d}, written once")
def step_held_once(context, order_id):
    _ok(_project(context).holds_keys_within([order_id], WITHIN_A_ROUTE_S))
    written = _project(context).written_more_than_once([order_id])
    assert not written, "the warehouse wrote %r times" % written


@then("orders {ids:OrderIds} were written once each")
def step_written_once_each(context, ids):
    written = _project(context).written_more_than_once(ids)
    assert not written, "orders written other than once: %r" % written


# -- what retention keeps and empties ---------------------------------------------------------


@given("the user has read orders {ids:OrderIds} of shop {shop:d}, ordered on {day:Day}, and they reached the "
       "warehouse")  # fmt: skip
def step_read_and_delivered(context, ids, shop, day):
    context.data_commands.read_orders(ids, shop, day, setup=True)
    context.deliveries.deliver_to_warehouse()


@given('a dataset of the shop\'s products, read whole on a worker, delivered to the route "{route:Name}"')
def step_products_on_worker(context, route):
    assert route == dp.WAREHOUSE, "the products go to the scenario's warehouse, not %r" % route
    _project(context).declare(products=True)
    _project(context).record_declared()
    _project(context).let_products_end()  # read whole at once, not slowly


@given("the worker logged its read of the products")
def step_products_read_logged(context):
    run_id = context.scenario_engine.queue_run(ep.PRODUCTS_FLOW)
    _ok(context.scenario_engine.run_succeeded(run_id))
    context.retention.logged_run = run_id
    assert context.retention.log_lines() > 0, "the worker's read of the products logged no line"


@given("the shop sent an event naming order {order_id:d}, which reached the warehouse")
def step_event_delivered(context, order_id):
    _project(context).shop_holds(order_id, status="paid")
    context.scenario_engine.running()
    context.event_commands.pushed_well([ec.trigger_event(order_id)])
    _ok(_project(context).holds_within(order_id, "paid", WITHIN_A_ROUTE_S))


@given("the shop's system is down when the shop sends an event naming order {order_id:d}")
def step_event_while_down(context, order_id):
    _project(context).shop_down()
    context.scenario_engine.running()
    context.event_commands.pushed_well([ec.trigger_event(order_id)])
    _ok(_project(context).asked_within(order_id, WITHIN_A_ROUTE_S))


@when("the keeping time of the orders' records has passed")
@when("the keeping time of the orders' events has passed")
@when("the keeping time of the warehouse's answers has passed")
@when("the keeping time of the flow's logs has passed")
def step_keeping_time_passes(context):
    context.retention.keeping_time_passes()


@then('version {number:d} of "{name:Name}" is expired, and its records are gone')
def step_version_expired(context, number, name):
    state, blocks = context.retention.version(_project(context).orders_dataset, number, *dp.shop_and_day(name))
    assert (state, blocks) == (rt.EXPIRED, 0), "version %d is %s, with %d record blocks" % (number, state, blocks)


@then('version {number:d} of "{name:Name}" still holds its records')
def step_version_kept(context, number, name):
    state, blocks = context.retention.version(_project(context).orders_dataset, number, *dp.shop_and_day(name))
    assert state == rt.SEALED and blocks > 0, "version %d is %s, with %d record blocks" % (number, state, blocks)


@then("a replay of version {number:d} to the warehouse is refused, saying its records have expired")
def step_replay_refused_expired(context, number):
    context.deliveries.replay(number, "the warehouse was restored from a backup")
    _ok(context.deliveries.refused(rt.EXPIRED_REFUSAL))


@then("the event naming order {order_id:d} is gone from the inbox")
def step_event_gone(context, order_id):
    states = context.event_commands.states_naming(order_id)
    assert states == [], "the inbox still holds events naming order %d: %r" % (order_id, states)


@then("the event naming order {order_id:d} still waits in the inbox")
def step_event_waits(context, order_id):
    states = context.event_commands.states_naming(order_id)
    assert states == [ec.WAITING], "the inbox holds events naming order %d: %r" % (order_id, states)


@then('following order {order_id:d} on the route "{route:Name}" shows it applied, with what was sent and answered no '
      "longer kept")  # fmt: skip
def step_followed_without_answers(context, order_id, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)
    _ok(context.retention.followed_applied_without_bodies(context.deliveries.follow(order_id, route)))


@then("the read's log lines are gone")
def step_log_lines_gone(context):
    lines = context.retention.log_lines()
    assert lines == 0, "the read still has %d log lines" % lines
