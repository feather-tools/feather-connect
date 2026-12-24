"""Steps of the pages under the dashboard's Overview (pages/overview_pages.py): the flow picture and the record
counts and search (run-monitoring), readiness (events-and-readiness) and the budgets (call-budgets).

The orders read and delivered, the flow that waits and the budget used up are the steps of deliveries_steps.py,
events_and_readiness_steps.py and call_budgets_steps.py; who is signed in, of connection_pages_steps.py."""

from datetime import datetime, timedelta

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp

THE_WAREHOUSE = "Warehouse"  # the test destination's own name: the project's warehouse uses no connection


@parse.with_pattern(r"\d{1,2} [A-Z][a-z]{2} \d{4}")
def _day(text):
    """A day as the words say it, "18 Oct 2026"."""
    return datetime.strptime(text, "%d %b %Y").date()


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted name: any text without a quote."""
    return text


register_type(CountedDay=_day, PageName=_name)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _full(name):
    """A dataset, flow or route of the shop's package by its full name."""
    return "%s.%s" % (dp.PACKAGE, name)


# -- the flow picture ----------------------------------------------------------------------


@when("the operator opens the flow picture")
def step_open_picture(context):
    context.flow_picture.open()


@then('it draws the orders going by the route "{route:PageName}" to the warehouse, with {count:d} record set aside')
def step_draws_orders(context, route, count):
    _ok(context.flow_picture.goes_through_problem(
        _full(dp.ORDERS), _full(dp.ORDERS_FLOW), _full(route), THE_WAREHOUSE))  # fmt: skip
    _ok(context.flow_picture.set_aside_problem(_full(route), count))


@then('the route "{route:PageName}" opens from the picture')
def step_route_opens(context, route):
    _ok(context.flow_picture.route_opens_problem(_full(route)))


# -- the record counts ----------------------------------------------------------------------


@when("the viewer opens today's record counts")
def step_open_today(context):
    context.record_counts.open_today()


@given("the viewer has opened the record counts of {day:CountedDay}")
@when("the viewer opens the record counts of {day:CountedDay}")
def step_open_day(context, day):
    context.record_counts.open_day(day)


@when("the viewer opens the same address again")
def step_open_again(context):
    context.record_counts.open_same_address()


@then("it shows the record counts of {day:CountedDay}")
def step_shows_day(context, day):
    _ok(context.record_counts.shows_day_problem(day, day + timedelta(days=1)))


@then("they count {count:d} new orders received")
def step_count_new(context, count):
    _ok(context.record_counts.received_problem(_full(dp.ORDERS), new=count, changed=0, deleted=0))


@then("they count no orders received")
def step_count_none(context):
    _ok(context.record_counts.received_problem(_full(dp.ORDERS), new=0, changed=0, deleted=0, unchanged=0))


@then('on the route "{route:PageName}" they count {applied:d} applied and {refused:d} refused, still set aside')
def step_count_sent(context, route, applied, refused):
    _ok(context.record_counts.sent_problem(_full(route), applied, refused, refused))


# -- the search -------------------------------------------------------------------------------


@when('the viewer searches for "{words:PageName}"')
def step_search(context, words):
    context.search_page.search(words)


@then("the search finds order {order_id:d}, and leads to its history")
def step_finds_order(context, order_id):
    _ok(context.search_page.finds_record_problem(_full(dp.ORDERS), str(order_id)))


@then("the search finds no route")
def step_finds_no_route(context):
    _ok(context.search_page.finds_no_route_problem())


# -- readiness and the budgets ------------------------------------------------------------------


@when("the viewer opens the readiness page")
def step_open_readiness(context):
    context.readiness_page.open()


@then('it shows the day {day:CountedDay} of "{flow:PageName}" waiting for order lines')
def step_waits_for_lines(context, day, flow):
    _ok(context.readiness_page.waits_problem(_full(flow), day, _full(dp.ORDER_LINES)))


@when("the viewer opens the budgets page")
def step_open_budgets(context):
    context.budgets_page.open()


@then('it shows "{budget:PageName}" with {used:d} of {calls:d} calls a day used, and {count:d} task waiting for it')
def step_budget_used(context, budget, used, calls, count):
    _ok(context.budgets_page.used_problem(budget, used, calls, count))
