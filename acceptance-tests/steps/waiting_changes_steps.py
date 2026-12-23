"""Steps of the approvals capability for what happens to a change that waits: what waits behind it, what
an approval sends and a rejection leaves (pages/price_project.py, pages/approvals.py). The steps for
what waits and what goes at once are in approvals_steps.py.

Where the words say that an item waits, and not how it came to, the step brings it about: the tills
get the item at EARLIER_PRICE, then its price moves more than the route's rule lets go."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages.approvals import BY_GROUP, NEVER
from pages.price_project import DEPARTMENT, TILLS

STORE = 12  # the store of an item the words name no store for
FIRST_ITEM = 1001  # the number of the first item of its list
EARLIER_PRICE = "100.00"  # what the tills have before the change that waits
DAIRY_ITEMS = 3  # the items of the department whose changes wait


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


# -- what waits still ---------------------------------------------------------------------------


@then('{count:d} deletes still wait for approval on "{route:QText}"')
def step_deletes_still_wait(context, count, route):
    _ok(context.approvals.deletes_wait(route, count))


@then("item {item:d} still waits for approval at {price:TillPrice}, with {count:d} later change behind it")
def step_item_still_waits(context, item, price, count):
    _ok(context.approvals.price_waits(TILLS, str(item), price, behind=count))


@then('the hold of "{department:QText}" has {count:d} later change behind it')
def step_department_has_behind(context, department, count):
    _ok(context.approvals.department_waits(TILLS, department, behind=count))
