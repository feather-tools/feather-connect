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


# -- the tills, stocked while nothing waits --------------------------------------------------


# -- the operator's own ------------------------------------------------------------------------


# -- the prices change ---------------------------------------------------------------------------


# -- part of what waits is approved -----------------------------------------------------------------


@then("the hold says {price:TillPrice} is the last value sent")
def step_hold_says_last_sent(context, price):
    _ok(context.approvals.last_value_sent(TILLS, price))


# -- the developer's test of the flow (pages/flow_tests.py) --------------------------------------------
