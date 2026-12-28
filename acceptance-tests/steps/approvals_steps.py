"""Steps of the approvals capability: a store's prices delivered to its tills, what waits for an
approver and what goes at once (pages/price_project.py, pages/approvals.py).

The words name one or two items; the ones deleted or marked not for sale are others, the last of the
store's list. Every quoted value is a QText: text with no quote in it."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.approval_rules import RULES_IN_WORDS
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


@parse.with_pattern("|".join(RULES_IN_WORDS))
def _rule(text):
    """A rule without a limit, in the spec's words: 'any new item'."""
    return text


register_type(QText=_text, TillPrice=_price, RuleInWords=_rule)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _give_prices(context, route, **options):
    """The scenario's project, its prices going to the route, recorded."""
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)
    context.price_project.give_prices(**options)


def _stock(context, store, count, prices):
    """The tills hold `count` items of the store, those in `prices` at that price: read and delivered, as setup."""
    context.price_project.stock_tills(store, count, FIRST_ITEM, prices)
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


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", which replaces a store\'s prices '
       "as a whole")  # fmt: skip
def step_prices_replacing_store(context, route):
    _give_prices(context, route, replaces_store=True)


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", which replaces a store\'s prices '
       "as a whole and leaves out items not for sale")  # fmt: skip
def step_prices_replacing_store_for_sale(context, route):
    _give_prices(context, route, replaces_store=True, only_for_sale=True)


@given("the tills hold {count:d} items of store {store:d}, item {item:d} among them at {price:TillPrice}")
def step_tills_hold(context, count, store, item, price):
    _stock(context, store, count, {item: price})


@given("the tills hold {count:d} items of store {store:d}, item {first:d} and item {second:d} among them at "
       "{price:TillPrice}")  # fmt: skip
def step_tills_hold_two_named(context, count, store, first, second, price):
    _stock(context, store, count, {first: price, second: price})


# -- what waits, as the operator says --------------------------------------------------


@given('the operator has said that a mass delete on "{route:QText}" is over {number:d} records and over {percent:d}%')
def step_mass_delete_is_both(context, route, number, percent):
    context.approvals.mass_delete_needs_both(route, number, percent)


@given('the route "{route:QText}" holds a price that moves more than {percent:d}%')
def step_route_holds_price_moves(context, route, percent):
    context.approvals.hold_price_moves(route, percent)


@given('the route "{route:QText}" holds a price below {limit:TillPrice}')
def step_route_holds_price_below(context, route, limit):
    context.approvals.hold_price_below(route, limit)


@given('the route "{route:QText}" holds the whole delivery for a price below {limit:TillPrice}')
def step_route_holds_delivery_for_price_below(context, route, limit):
    context.approvals.hold_price_below(route, limit, whole_delivery=True)


@given('the route "{route:QText}" holds {rule:RuleInWords}')
def step_route_holds_in_words(context, route, rule):
    context.approvals.hold_in_words(route, rule)


@given('a delivery that would delete {count:d} of those items waits for approval on "{route:QText}"')
def step_delete_of_some_waits(context, count, route):
    (store,) = context.price_project.stores
    held = context.price_project.items_held(store)
    context.price_project.delete_items(store, count)
    context.price_project.deliver()
    _ok(context.approvals.whole_delivery_waits(route, "would delete %d of %d records" % (count, held)))


@given('a delivery that would delete all {count:d} items of store {store:d} waits for approval on "{route:QText}"')
def step_delete_of_all_waits(context, count, store, route):
    _stock(context, store, count, {})
    context.price_project.delete_items(store, count)
    context.price_project.deliver()
    _ok(context.approvals.whole_delivery_waits(route, "would delete %d of %d records" % (count, count)))


@given("those {count:d} items are back at the source, item {item:d} has changed to {price:TillPrice}, and the prices "
       "are delivered")  # fmt: skip
def step_items_back_and_price_changed(context, count, item, price):
    project = context.price_project
    assert len(project.removed) == count, "%d items were deleted" % len(project.removed)
    project.put_back_items()
    project.change_item(project.store_of(item), item, price=price)
    project.deliver()


# -- the prices change and are delivered --------------------------------------------------


@when("item {item:d} of store {store:d} changes to {price:TillPrice} and the prices are delivered")
def step_price_changes(context, item, store, price):
    context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


@when("item {item:d} of store {store:d} changes to {price:TillPrice}, item {other:d} changes to "
      "{other_price:TillPrice}, and the prices are delivered")  # fmt: skip
def step_two_prices_change(context, item, store, price, other, other_price):  # noqa: PLR0913 - the words' parts
    context.price_project.change_item(store, item, price=price)
    context.price_project.change_item(store, other, price=other_price)
    context.changed_items = [item, other]
    context.price_project.deliver()


@when('the unit of item {item:d} changes from "{before:QText}" to "{after:QText}" and the prices are delivered')
def step_unit_changes(context, item, before, after):
    project = context.price_project
    store = project.store_of(item)
    unit = project.stores[store][item].unit
    assert unit == before, "item %d is sold by the %r" % (item, unit)
    project.change_item(store, item, unit=after)
    project.deliver()


@when("item {item:d} of store {store:d} is deleted at the source and the prices are delivered")
def step_item_deleted(context, item, store):
    assert context.price_project.store_of(item) == store, "item %d is not of store %d" % (item, store)
    context.price_project.delete_item(item)
    context.price_project.deliver()


@when("item {item:d} is added to store {store:d} at {price:TillPrice} and the prices are delivered")
def step_item_added(context, item, store, price):
    context.price_project.add_item(store, item, price)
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


@when("{count:d} items of store {store:d} are marked not for sale and the prices are delivered")
def step_items_not_for_sale(context, count, store):
    for item in context.price_project.last_items(store, count):
        context.price_project.change_item(store, item, for_sale=False)
    context.price_project.deliver()


@when('an approver approves it, saying "{reason:QText}", and the prices are delivered')
def step_approves_with_reason(context, reason):
    context.approvals.approve(TILLS, reason)
    context.price_project.deliver()


@when('an approver rejects the delivery that waits, saying "{reason:QText}", and the prices are delivered')
def step_rejects_delivery(context, reason):
    context.approvals.reject(TILLS, reason)
    context.price_project.deliver()


# -- what the tills have ----------------------------------------------------------------------


@then("the tills have item {item:d} at {price:TillPrice}")
@then("the tills still have item {item:d} at {price:TillPrice}")
def step_tills_have_item(context, item, price):
    _has_price(context, item, price)


@then("the tills still have items {first:d} and {second:d} at {price:TillPrice}")
def step_tills_have_two_items(context, first, second, price):
    _has_price(context, first, price)
    _has_price(context, second, price)


@then("the tills have {count:d} items of store {store:d}")
@then("the tills still have {count:d} items of store {store:d}")
def step_tills_have_items(context, count, store):
    _has_items(context, store, count)


@then("the tills have {count:d} items of store {store:d}, item {item:d} among them at {price:TillPrice}")
def step_tills_have_items_one_at(context, count, store, item, price):
    _has_items(context, store, count)
    _has_price(context, item, price)


@then("the tills have no items of store {store:d}")
def step_tills_have_no_items(context, store):
    _has_items(context, store, 0)


# -- what waits ---------------------------------------------------------------------------------


@then('nothing waits for approval on "{route:QText}"')
def step_nothing_waits(context, route):
    _ok(context.approvals.nothing_waits(route))


@then('{count:d} deletes wait for approval on "{route:QText}", because they "{reason:QText}"')
def step_deletes_wait(context, count, route, reason):
    _ok(context.approvals.deletes_wait(route, count, reason))


@then('the whole delivery waits for approval on "{route:QText}", because it "{reason:QText}"')
def step_whole_delivery_waits(context, route, reason):
    _ok(context.approvals.whole_delivery_waits(route, reason))


@then('the whole delivery waits for approval on "{route:QText}", because the "{reason:QText}" of item {item:d}')
def step_whole_delivery_waits_for_item(context, route, reason, item):
    _ok(context.approvals.whole_delivery_waits(route, reason, key=str(item)))


@then('item {item:d} waits for approval on "{route:QText}", because its "{reason:QText}"')
@then('item {item:d} waits for approval on "{route:QText}", because it "{reason:QText}"')
def step_item_waits(context, item, route, reason):
    _ok(context.approvals.only_change_waits(route, str(item), reason))


@then('two changes wait for approval on "{route:QText}": item {first:d}, because its "{first_reason:QText}", and item '
      '{second:d}, because it "{second_reason:QText}"')  # fmt: skip
def step_two_changes_wait(context, route, first, first_reason, second, second_reason):
    _ok(context.approvals.changes_wait(route, [(str(first), first_reason), (str(second), second_reason)]))


@then('both changes wait for approval on "{route:QText}"')
def step_both_changes_wait(context, route):
    _ok(context.approvals.whole_delivery_of(route, [str(item) for item in context.changed_items]))
