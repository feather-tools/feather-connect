"""Steps of the approvals capability for what happens to a change that waits: what waits behind it, what
an approval sends and a rejection leaves (pages/price_project.py, pages/approvals.py; for the orders sent
as one line per item, pages/order_ledger_project.py). The steps for what waits and what goes at once are
in approvals_steps.py.

Where the words say that an item waits, and not how it came to, the step brings it about: the tills
get the item at EARLIER_PRICE, then its price moves more than the route's rule lets go."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.approvals import BY_GROUP, EVERY_RECORD, NEVER
from pages.delivery_project import LEDGER
from pages.order_ledger_project import LINE
from pages.price_project import DEPARTMENT, ITEM, TILLS

STORE = 12  # the store of an item the words name no store for
FIRST_ITEM = 1001  # the number of the first item of its list
EARLIER_PRICE = "100.00"  # what the tills have before the change that waits
DAIRY_ITEMS = 3  # the items of the department whose changes wait
HELD_PRICE = "200.00"  # a price that waits, where the words name none
PERCENT = 30  # how far a price may move where the words name no rule
RATE, LATER_RATE = "0.80", "0.90"  # euros for one unit of the source's prices: when the change is held, and since
SMALL_STORE, MASS_DELETE = 20, 12  # a store's items, and enough of them deleted at once to wait for approval


# The types these steps share with approvals_steps.py, registered here too, as each step file does.
@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _price(text):
    """A price as a scenario writes it, kept as its text: '100.00'."""
    return text


@parse.with_pattern(r"\d+(?:, \d+)* and \d+")
def _items(text):
    """Items as a scenario writes them, in its order: '1003, 1001 and 1002'."""
    return [int(number) for number in text.replace(" and ", ", ").split(", ")]


register_type(QText=_text, TillPrice=_price, ItemNumbers=_items)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _change_price(context, item, price):
    """The item's price changes at the source, and the prices are delivered."""
    project = context.price_project
    project.change_item(project.store_of(item), item, price=price)
    project.deliver()


def _waits_at(context, item, price, later=()):
    """As setup: the item's change to that price waits, its later prices behind it, in order."""
    if not context.price_project.has_item(item):
        context.price_project.stock_tills(STORE, 1, item, {item: EARLIER_PRICE})
    context.price_project.note_received()
    for each in (price, *later):
        _change_price(context, item, each)
    _ok(context.approvals.price_waits(TILLS, str(item), price, behind=len(later)))


# -- what waits already -------------------------------------------------------------------


@given("the tills hold item {item:d} of store {store:d} at {price:TillPrice}")
def step_tills_hold_item(context, item, store, price):
    context.price_project.stock_tills(store, 1, item, {item: price})


@given('{count:d} deletes of store {store:d} wait for approval on "{route:QText}"')
@given('the deletes of {count:d} other items of store {store:d} wait for approval on "{route:QText}"')
def step_deletes_already_wait(context, count, store, route):
    held = context.price_project.items_held(store)
    context.price_project.delete_items(store, count)
    context.price_project.deliver()
    _ok(context.approvals.deletes_wait(route, count, "would delete %d of %d records" % (count, held)))


@given("item {item:d} waits for approval at {price:TillPrice}")
def step_item_waits_at(context, item, price):
    _waits_at(context, item, price)


@given("item {item:d} of store {store:d} waits for approval at {price:TillPrice}, with a later change to "
       "{later:TillPrice} behind it")  # fmt: skip
def step_item_waits_with_one_behind(context, item, store, price, later):
    assert store == STORE, "the item is one of store %d" % STORE
    _waits_at(context, item, price, [later])


@given("item {item:d} waits for approval at {price:TillPrice}, with later changes to {first:TillPrice} and then to "
       "{second:TillPrice} behind it")  # fmt: skip
def step_item_waits_with_two_behind(context, item, price, first, second):
    _waits_at(context, item, price, [first, second])


@given('the operator has set "{route:QText}" to approve by department')
def step_approves_by_department(context, route):
    context.approvals.by_group(route, DEPARTMENT)


@given('the changes of the department "{department:QText}" wait for approval on "{route:QText}"')
def step_department_waits(context, department, route):
    """The tills get the department's items before the route asks for approval: its mode is set again after that."""
    context.approvals.set_mode(route, NEVER)
    context.price_project.stock_tills(
        STORE, DAIRY_ITEMS, FIRST_ITEM, dict.fromkeys(range(FIRST_ITEM, FIRST_ITEM + DAIRY_ITEMS), EARLIER_PRICE)
    )
    context.approvals.set_mode(route, BY_GROUP)
    _change_price(context, FIRST_ITEM, "110.00")
    _ok(context.approvals.department_waits(route, department))


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", which turns each price into euros '
       "at the day's rate")  # fmt: skip
def step_prices_in_euros(context, route):
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)
    context.price_project.give_prices(in_euros=True)
    context.price_project.set_rate(RATE)


@given("item {item:d} waits for approval at {price:TillPrice} euros")
def step_item_waits_in_euros(context, item, price):
    """The source's prices are the ones worth EARLIER_PRICE and then that price, in euros, at the day's rate."""
    before, after = ("%.2f" % (Decimal(euros) / Decimal(RATE)) for euros in (EARLIER_PRICE, price))
    context.approvals.hold_price_moves(TILLS, PERCENT)
    context.price_project.stock_tills(STORE, 1, item, {item: before})
    _change_price(context, item, after)
    _ok(context.approvals.price_waits(TILLS, str(item), price))


@given("the day's rate has changed since")
def step_rate_changed(context):
    context.price_project.set_rate(LATER_RATE)


@given('a dataset of orders delivered to the route "{route:QText}", which sends each order as one line per item')
def step_orders_as_lines(context, route):
    assert route == LEDGER, "the project's orders go to %r, not %r" % (LEDGER, route)
    context.order_ledger.give()


@given('the lines "{first:QText}" and "{second:QText}" wait for approval on "{route:QText}"')
def step_lines_wait(context, first, second, route):
    context.ledger_approvals.set_mode(route, EVERY_RECORD)
    context.order_ledger.deliver_lines([first, second])
    _ok(context.ledger_approvals.records_wait(route, LINE, [first, second]))


@given("an approver has rejected the delete of item {item:d} of store {store:d}")
def step_delete_was_rejected(context, item, store):
    """The item was one of a mass delete, so on its own it would go at once: only the rejection makes it wait."""
    project = context.price_project
    project.stock_tills(store, SMALL_STORE, item)
    project.delete_items(store, MASS_DELETE - 1)
    project.delete_item(item)
    project.deliver()
    _ok(context.approvals.deletes_wait(TILLS, MASS_DELETE))
    context.approvals.reject(TILLS, "the item is still sold")
    context.rejected_item = str(item)


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose values the hub can read')
def step_prices_to_readable_tills(context, route):
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)
    context.price_project.give_prices(readable=True)


@given("item {item:d} of store {store:d} waits for approval, at {now:TillPrice} now and at {price:TillPrice} if "
       "approved")  # fmt: skip
def step_item_waits_over_price(context, item, store, now, price):
    context.approvals.hold_price_moves(TILLS, PERCENT)
    context.price_project.stock_tills(store, 1, item, {item: now})
    context.price_project.note_received()
    _change_price(context, item, price)
    _ok(context.approvals.price_waits_over(TILLS, str(item), now, price))


@given("the store has changed item {item:d} to {price:TillPrice} at its tills")
def step_changed_at_tills(context, item, price):
    context.price_project.change_at_tills(context.price_project.store_of(item), item, price)


@given("items {items:ItemNumbers} of store {store:d} changed in that order, and wait for approval")
def step_items_wait_in_order(context, items, store):
    """Each change is read and delivered on its own, so the order they came in is not the order of their numbers."""
    context.approvals.hold_price_moves(TILLS, PERCENT)
    context.price_project.stock_tills(store, len(items), min(items), dict.fromkeys(items, EARLIER_PRICE))
    context.price_project.note_received()
    for item in items:
        _change_price(context, item, HELD_PRICE)
    _ok(context.approvals.records_waiting(TILLS, [str(item) for item in items]))


# -- later changes, and decisions ------------------------------------------------------------


@when('another item of "{department:QText}" changes to {price:TillPrice} and the prices are delivered')
def step_another_item_changes(context, department, price):
    context.other_item = context.price_project.items_of_department(department)[-1]
    assert context.other_item != FIRST_ITEM, "the department has only the item that waits"
    _change_price(context, context.other_item, price)


@when("an approver approves the change to {price:TillPrice} and the prices are delivered")
def step_approves_change(context, price):
    _ok(context.approvals.only_price_waits(TILLS, price))
    context.approvals.approve(TILLS)
    context.price_project.deliver()


@when('an approver rejects the change to {price:TillPrice}, saying "{reason:QText}", and the prices are delivered')
def step_rejects_change(context, price, reason):
    _ok(context.approvals.only_price_waits(TILLS, price))
    context.approvals.reject(TILLS, reason)
    context.price_project.deliver()


@when("an approver approves it and the prices are delivered")
def step_approves(context):
    context.approvals.approve(TILLS)
    context.price_project.deliver()


@when("an approver approves them all and the prices are delivered")
def step_approves_all(context):
    context.approvals.approve_all(TILLS)
    context.price_project.deliver()


@when("an approver approves them and the orders are delivered")
def step_approves_lines(context):
    context.ledger_approvals.approve(LEDGER)
    context.order_ledger.deliver()


@when('an approver rejects them, saying "{reason:QText}"')
def step_rejects_all(context, reason):
    context.approvals.reject(TILLS, reason)


@when("an operator sends that record again and the prices are delivered")
def step_record_sent_again(context):
    deliveries = context.price_project.deliveries
    deliveries.ended_well(deliveries.resend(context.rejected_item, TILLS))
    context.price_project.deliver()


# -- what the tills have and were sent ----------------------------------------------------------


@then("that item still has its earlier price at the tills")
def step_other_item_has_earlier_price(context):
    held = context.price_project.price_held(context.other_item)
    assert held == Decimal(EARLIER_PRICE), "the tills have item %d at %s, not at %s" % (
        context.other_item, held, EARLIER_PRICE)  # fmt: skip


@then("the tills received item {item:d} at {first:TillPrice} and then at {second:TillPrice}")
def step_tills_received_in_order(context, item, first, second):
    received = context.price_project.prices_received_since(item)
    assert received == [Decimal(first), Decimal(second)], "the tills received item %d at %r" % (item, received)


@then("the tills never received item {item:d} at {first:TillPrice} or at {second:TillPrice}")
def step_tills_never_received(context, item, first, second):
    received = context.price_project.prices_received_since(item)
    assert not {Decimal(first), Decimal(second)} & set(received), "the tills received item %d at %r" % (item, received)


@then("the tills have item {item:d} at {price:TillPrice} euros")
def step_tills_have_item_in_euros(context, item, price):
    held = context.price_project.price_held(item)
    assert held == Decimal(price), "the tills have item %d at %s euros, not at %s" % (item, held, price)


@then("the tills received items {items:ItemNumbers} in that order")
def step_tills_received_items(context, items):
    received = [change[ITEM] for change in context.price_project.received_since()]
    assert received == [str(item) for item in items], "the tills received %r" % received


@then("nothing is sent for item {item:d}")
def step_nothing_sent(context, item):
    received = context.price_project.prices_received_since(item)
    assert not received, "the tills received item %d at %r" % (item, received)


@then('"{route:QText}" has the lines "{first:QText}" and "{second:QText}"')
def step_ledger_has_lines(context, route, first, second):
    assert route == LEDGER, "the orders go to %r, not %r" % (LEDGER, route)
    held = context.order_ledger.lines_held()
    assert held == sorted([first, second]), "%s has the lines %r" % (route, held)


# -- what waits still, or is set aside ---------------------------------------------------------------------------


@then('{count:d} deletes still wait for approval on "{route:QText}"')
def step_deletes_still_wait(context, count, route):
    _ok(context.approvals.deletes_wait(route, count))


@then("item {item:d} still waits for approval at {price:TillPrice}, with {count:d} later change behind it")
def step_item_still_waits(context, item, price, count):
    _ok(context.approvals.price_waits(TILLS, str(item), price, behind=count))


@then('item {item:d} waits for approval on "{route:QText}" again, at {now:TillPrice} now and at {price:TillPrice} if '
      "approved")  # fmt: skip
def step_item_waits_again(context, item, route, now, price):
    _ok(context.approvals.price_waits_over(route, str(item), now, price))


@then('the hold of "{department:QText}" has {count:d} later change behind it')
def step_department_has_behind(context, department, count):
    _ok(context.approvals.department_waits(TILLS, department, behind=count))


@then('{count:d} records of "{route:QText}" are set aside, saying "{reason:QText}"')
def step_records_set_aside(context, count, route, reason):
    _ok(context.approvals.set_aside_saying(route, count, reason))


@then('the delete of item {item:d} waits for approval on "{route:QText}"')
def step_delete_waits(context, item, route):
    _ok(context.approvals.delete_waits(route, str(item)))
