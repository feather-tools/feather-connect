"""Steps of the approvals capability: a store's prices delivered to its tills, what waits for an
approver and what goes at once (pages/price_project.py, pages/approvals.py).

The words name one or two items; the ones deleted or marked not for sale are others, the last of the
store's list. Every quoted value is a QText: text with no quote in it."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.price_project import TILLS

FIRST_ITEM = 1001  # the number of the first item of store 12's list, which the words name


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


def _give_prices(context, route, **options):
    """The scenario's project, its prices going to the route, recorded."""
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)
    context.price_project.give_prices(**options)


def _stock(context, store, count, prices):
    """The tills hold `count` items of the store, those in `prices` at that price: read and delivered, as setup."""
    project = context.price_project
    project.stock(store, count, FIRST_ITEM, prices)
    project.deliver()
    assert project.items_held(store) == count, "the tills have %d items of store %d, not %d" % (
        project.items_held(store), store, count)  # fmt: skip
    for item, price in prices.items():
        _has_price(context, item, price)


def _has_price(context, item, price):
    held = context.price_project.price_held(item)
    assert held == Decimal(price), "the tills have item %d at %s, not at %s" % (item, held, price)


def _has_items(context, store, count):
    held = context.price_project.items_held(store)
    assert held == count, "the tills have %d items of store %d, not %d" % (held, store, count)


# -- the prices, their route and the tills -----------------------------------------


@given('a dataset of prices, split by store, delivered to the route "{route:QText}"')
def step_prices_to_route(context, route):
    _give_prices(context, route)


@given("the tills hold {count:d} items of store {store:d}, item {item:d} among them at {price:TillPrice}")
def step_tills_hold(context, count, store, item, price):
    _stock(context, store, count, {item: price})


# -- what waits, as the operator says --------------------------------------------------


@given('the operator has said that a mass delete on "{route:QText}" is over {number:d} records and over {percent:d}%')
def step_mass_delete_is_both(context, route, number, percent):
    context.approvals.mass_delete_needs_both(route, number, percent)


# -- the prices change and are delivered --------------------------------------------------


@when("item {item:d} of store {store:d} changes to {price:TillPrice} and the prices are delivered")
def step_price_changes(context, item, store, price):
    context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


@when("{count:d} items of store {store:d} are deleted at the source and the prices are delivered")
def step_items_deleted(context, count, store):
    context.price_project.delete_items(store, count)
    context.price_project.deliver()


@when("{count:d} items of store {store:d} are deleted at the source, item {item:d} changes to {price:TillPrice}, and "
      "the prices are delivered")  # fmt: skip
def step_items_deleted_and_price_changes(context, count, store, item, price):
    context.price_project.delete_items(store, count)
    context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


# -- what the tills have ----------------------------------------------------------------------


@then("the tills have item {item:d} at {price:TillPrice}")
@then("the tills still have item {item:d} at {price:TillPrice}")
def step_tills_have_item(context, item, price):
    _has_price(context, item, price)


@then("the tills have {count:d} items of store {store:d}")
@then("the tills still have {count:d} items of store {store:d}")
def step_tills_have_items(context, count, store):
    _has_items(context, store, count)


# -- what waits ---------------------------------------------------------------------------------


@then('nothing waits for approval on "{route:QText}"')
def step_nothing_waits(context, route):
    _ok(context.approvals.nothing_waits(route))


@then('{count:d} deletes wait for approval on "{route:QText}", because they "{reason:QText}"')
def step_deletes_wait(context, count, route, reason):
    _ok(context.approvals.deletes_wait(route, count, reason))
