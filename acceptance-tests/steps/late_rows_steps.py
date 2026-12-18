"""Steps of the stored-data capability added by events-and-readiness: a row
turning up late inside the look-back, read by a worker, is taken once (HC-04),
with the projects and engine of pages/events_project.py and
pages/scenario_engine.py.

Every quoted value is a Name: text with no quote in it."""

from datetime import UTC, datetime, timedelta

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp
from pages import events_project as ep

WITHIN_A_ROUTE_S = 60  # a seal, then a worker's delivery
# The orders' change times, before now: order 1003 turns up later with a time between the two.
CHANGED_MINUTES_AGO = {1001: 30, 1002: 10}
LATE_MINUTES_AGO = 20


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d+(?:, \d+)*(?: and \d+)?")
def _ids(text):
    """Orders as a scenario writes them: '1001, 1002 and 1003'."""
    return [int(number) for number in text.replace(" and ", ", ").split(", ")]


register_type(Name=_name, OrderIds=_ids)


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
