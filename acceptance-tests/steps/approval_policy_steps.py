"""Steps of the approvals capability for who says what waits: the flow's own rules and its precondition,
the operator's changes to them, and a route's modes (pages/price_project.py, pages/approvals.py; the
rules in pages/approval_rules.py). The other steps of the capability are in approvals_steps.py,
waiting_changes_steps.py and hold_decisions_steps.py.

"That limit" and "that rule" are the ones the scenario's flow has: a percentage is how far a price may
move, a price the least one that goes."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import approval_rules as rules
from pages.price_project import DEPARTMENT, STORE, TILLS

FIRST_ITEM = 1001  # the number of the first item of a store's list, which the words name


# The types these steps share with approvals_steps.py, registered here too, as each step file does.
@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _price(text):
    """A price as a scenario writes it, kept as its text: '100.00'."""
    return text


register_type(QText=_text, TillPrice=_price)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem



def _tills(route):
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)


def _stock_items(context, prices, departments=None):
    """The tills hold those items, {item: (store, price)}, whatever the route's flow says of approval."""
    project = context.price_project
    with context.approvals.letting_all_go(TILLS):
        for item, (store, price) in prices.items():
            project.add_item(store, item, price)
            project.change_item(store, item, department=(departments or {}).get(item, "dairy"))
        project.deliver()
    for item, (_store, price) in prices.items():
        held = project.price_held(item)
        assert held == Decimal(price), "the tills have item %d at %s, not at %s" % (item, held, price)


# -- the flow's own rules, and what the hub can read ----------------------------------------


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose values the hub cannot read')
def step_prices_to_unreadable_tills(context, route):
    _tills(route)
    context.price_project.give_prices()


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose flow says clearance items '
       "need approval")  # fmt: skip
def step_flow_says_clearance_items(context, route):
    _tills(route)
    context.price_project.give_prices_with_precondition()


# -- the tills, stocked while nothing waits --------------------------------------------------


@given("the tills hold {count:d} items of store {store:d}, the clearance item {item:d} among them at {price:TillPrice}")
def step_tills_hold_clearance_item(context, count, store, item, price):
    project = context.price_project
    with context.approvals.letting_all_go(TILLS):
        project.stock(store, count, FIRST_ITEM, {item: price})
        project.change_item(store, item, clearance=True)
        project.deliver()
    held = (project.items_held(store), project.price_held(item))
    assert held == (count, Decimal(price)), "the tills have %d items, item %d at %s" % (held[0], item, held[1])


# -- the operator's own ------------------------------------------------------------------------


@given("the operator has switched that rule off")
def step_rule_switched_off(context):
    context.approvals.set_rule(TILLS, rules.CLEARANCE_ITEMS, rules.OFF)


# -- the prices change ---------------------------------------------------------------------------


# -- part of what waits is approved -----------------------------------------------------------------


@then("the hold says {price:TillPrice} is the last value sent")
def step_hold_says_last_sent(context, price):
    _ok(context.approvals.last_value_sent(TILLS, price))


# -- the developer's test of the flow (pages/flow_tests.py) --------------------------------------------


@given('the developer\'s test gives the flow "{flow:QText}" item {item:d} at {price:TillPrice} and the clearance item '
       '{clearance:d} at {low_price:TillPrice} from memory, sent to the destination "{destination:QText}"')  # fmt: skip
def step_test_gives_items(context, flow, item, price, clearance, low_price, destination):  # noqa: PLR0913 - the words' parts
    prices = context.flow_tests.gives_prices(flow, destination)
    prices.give(item, price)
    prices.give(clearance, low_price, clearance=True)


@given('the route "{route:QText}" says clearance items need approval')
def step_test_route_says_clearance(context, route):
    prices = context.flow_tests.price_flow
    assert route == prices.destination, "the flow's prices go to %r, not %r" % (prices.destination, route)
    prices.clearance_needs_approval = True


@then('"{destination:QText}" received item {item:d} only')
def step_test_received_item(context, destination, item):
    _ok(context.flow_tests.received(destination, [("upsert", item)]))


@then('item {item:d} waits for approval on "{route:QText}"')
def step_test_item_waits(context, item, route):
    assert route == context.flow_tests.price_flow.destination, "the test's flow has no route %r" % route
    _ok(context.flow_tests.holds([(item, "upsert")]))
