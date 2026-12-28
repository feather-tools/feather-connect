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


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose flow holds a price that '
       "moves more than {percent:d}%")  # fmt: skip
def step_flow_holds_price_moves(context, route, percent):
    _tills(route)
    context.price_project.give_prices_with_rule(rules.price_moves(percent))


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose flow requires approval for a '
       "price below {limit:TillPrice}")  # fmt: skip
def step_flow_requires_price_below(context, route, limit):
    _tills(route)
    context.price_project.give_prices_with_rule(rules.price_below(limit), required=True)


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose flow requires approval for '
       "every delete")  # fmt: skip
def step_flow_requires_every_delete(context, route):
    _tills(route)
    context.price_project.give_prices_with_rule(rules.RULES_IN_WORDS["any delete"], required=True)


@given('a dataset of prices, split by store, delivered to the route "{route:QText}", whose flow says clearance items '
       "need approval")  # fmt: skip
def step_flow_says_clearance_items(context, route):
    _tills(route)
    context.price_project.give_prices_with_precondition()


@given("a new version of the flow requires approval for a price below {limit:TillPrice}")
def step_new_version_requires(context, limit):
    context.price_project.install_with_rule(rules.price_below(limit))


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


@given("the tills hold item {first:d} of store {store:d} and item {second:d} of store {other:d}, each at "
       "{price:TillPrice}")  # fmt: skip
def step_tills_hold_two_stores(context, first, store, second, other, price):  # noqa: PLR0913 - the words' parts
    _stock_items(context, {first: (store, price), second: (other, price)})


@given("the tills hold the dairy item {dairy:d} and the bakery item {bakery:d} of store {store:d}, each at "
       "{price:TillPrice}")  # fmt: skip
def step_tills_hold_two_departments(context, dairy, bakery, store, price):
    _stock_items(context, {dairy: (store, price), bakery: (store, price)}, {dairy: "dairy", bakery: "bakery"})


# -- the operator's own ------------------------------------------------------------------------


@given("the operator has switched that rule off")
def step_rule_switched_off(context):
    context.approvals.set_rule(TILLS, rules.CLEARANCE_ITEMS, rules.OFF)


@given("the operator has set that rule to hold the whole department")
def step_rule_holds_department(context):
    context.approvals.group_is(TILLS, DEPARTMENT)
    context.approvals.set_rule(TILLS, rules.CLEARANCE_ITEMS, rules.FLOW_CODE_HOLDING_GROUP)


@given("a new version of the flow no longer has it")
def step_new_version_without_precondition(context):
    context.price_project.install_without_precondition()


@then('the settings of "{route:QText}" say the operator\'s change no longer applies')
def step_settings_say_lapsed(context, route):
    _ok(context.approvals.shows_lapsed(route, rules.CLEARANCE_ITEMS, rules.FLOW_CODE_HOLDING_GROUP))


@given("the operator has set that limit to {percent:d}%")
def step_limit_set_to_percent(context, percent):
    context.approvals.hold_price_moves(TILLS, percent)


@given("the operator has set that limit to {percent:d}%, then cleared it")
def step_limit_set_then_cleared(context, percent):
    context.approvals.hold_price_moves(TILLS, percent)
    context.approvals.clear_rule(TILLS, rules.PRICE_MOVES)


@given("the operator has set that limit to {limit:TillPrice}")
def step_limit_set_to_price(context, limit):
    context.approvals.hold_price_below(TILLS, limit)


@when("the operator sets that limit to {limit:TillPrice}")
def step_operator_sets_limit(context, limit):
    context.approvals.try_rule(TILLS, *rules.price_below(limit))


@then("the change is refused, because the flow requires at least {limit:TillPrice}")
def step_loosening_refused(context, limit):
    _ok(context.approvals.loosening_refused(limit))


@then('the settings of "{route:QText}" show {operators:d}% as the operator\'s and {flows:d}% as the flow\'s')
def step_settings_show_both(context, route, operators, flows):
    name, line = rules.price_moves(operators)
    _ok(context.approvals.shows_rule(route, name, line, rules.price_moves(flows)[1]))


@given('the operator has set the rule "{line:QText}" on "{route:QText}" at the command line')
def step_rule_set_at_command_line(context, line, route):
    """The line as the words write it, in symbols or the earlier words, under the name of a rule of how far a price
    moves."""
    context.approvals.set_rule(route, rules.PRICE_MOVES, line)


@then('the settings of "{route:QText}" show that rule as "{line:QText}"')
def step_settings_show_rule_as(context, route, line):
    _ok(context.approvals.shows_rule_as(route, rules.PRICE_MOVES, line))


@given('the operator has set "{route:QText}" to no approval')
def step_no_approval(context, route):
    context.approvals.set_mode(route, rules.NEVER)


@given('the operator has set "{route:QText}" to approve every record')
def step_approves_every_record(context, route):
    context.approvals.set_mode(route, rules.EVERY_RECORD)


@given('the operator has set "{route:QText}" to approve by slice')
def step_approves_by_slice(context, route):
    context.approvals.by_group(route, rules.SLICE)


@given('the operator has set "{route:QText}" to approve by department')
def step_approves_by_department(context, route):
    context.approvals.by_group(route, DEPARTMENT)


@given('the route "{route:QText}" only watches for a price that moves more than {percent:d}%')
def step_route_only_watches(context, route, percent):
    context.approvals.hold_price_moves(route, percent)
    context.approvals.set_mode(route, rules.WATCH)


# -- the prices change ---------------------------------------------------------------------------


@when("every item of store {store:d} is deleted at the source and the prices are delivered")
def step_every_item_deleted(context, store):
    context.price_project.delete_items(store, len(context.price_project.stores[store]))
    context.price_project.deliver()


@when("items {first:d} and {second:d} of store {store:d} change to {price:TillPrice} and the prices are delivered")
def step_items_of_store_change(context, first, second, store, price):
    for item in (first, second):
        context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


@when("items {first:d} and {second:d} change to {price:TillPrice} and the prices are delivered")
def step_items_change(context, first, second, price):
    project = context.price_project
    for item in (first, second):
        project.change_item(project.store_of(item), item, price=price)
    project.deliver()


# -- part of what waits is approved -----------------------------------------------------------------


@when("an approver approves item {item:d} only, and the prices are delivered")
def step_approves_item(context, item):
    context.approvals.approve_record(TILLS, str(item))
    context.price_project.deliver()


@when("an approver approves the hold of store {store:d}, and the prices are delivered")
def step_approves_store(context, store):
    context.approvals.approve_group(TILLS, STORE, store)
    context.price_project.deliver()


@when('an approver approves the hold of the department "{department:QText}", and the prices are delivered')
def step_approves_department(context, department):
    context.approvals.approve_group(TILLS, DEPARTMENT, department)
    context.price_project.deliver()


@then('item {item:d} still waits for approval on "{route:QText}"')
def step_item_still_waits(context, item, route):
    _ok(context.approvals.records_waiting(route, [str(item)]))


@then("the hold says {price:TillPrice} is the last value sent")
def step_hold_says_last_sent(context, price):
    _ok(context.approvals.last_value_sent(TILLS, price))


@then("the delivery says {count:d} change would have waited")
def step_would_have_waited(context, count):
    _ok(context.approvals.would_have_waited(TILLS, rules.PRICE_MOVES, count))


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
