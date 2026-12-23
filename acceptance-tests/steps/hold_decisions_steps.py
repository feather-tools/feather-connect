"""Steps for deciding a hold: when a reason is needed and when a hold has waited too long (approvals), and what
an approver's token sees of a hold and decides of it (server-commands). The holds are of the prices'
route "tills" (pages/price_project.py, pages/approvals.py); those of the orders' whole deliveries are in
holds_steps.py.

Where the words say only that something waits, the step brings it about on an environment of the
scenario's own: the tills get their items, then what changes is what the route's rules hold."""

import parse
from behave import given, register_type, then, when

from pages import approval_rules as rules
from pages import delivery_commands as dc
from pages.price_project import TILLS

STORE, FIRST_ITEM = 12, 1001  # the store and the first of its items
EARLIER_PRICE, HELD_PRICE = "100.00", "200.00"  # what the tills have, and a price that waits
PERCENT = 30  # how far a price may move before it waits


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



def _tills_of(context, environment, count, protected=False):
    """The environment, its prices going to the tills, which hold `count` items; moved prices and deletes wait."""
    context.server_commands.start(environment, protected=protected)
    context.price_project.give_prices()
    items = range(FIRST_ITEM, FIRST_ITEM + count)
    context.price_project.stock_tills(STORE, count, FIRST_ITEM, dict.fromkeys(items, EARLIER_PRICE))
    context.approvals.hold_price_moves(TILLS, PERCENT)
    context.approvals.hold_in_words(TILLS, "any delete")


def _price_change_waits(context, environment, protected=False):
    """One item's price change waits on the environment."""
    _tills_of(context, environment, 1, protected)
    context.price_project.change_item(STORE, FIRST_ITEM, price=HELD_PRICE)
    context.price_project.deliver()
    _ok(context.approvals.price_waits(TILLS, str(FIRST_ITEM), HELD_PRICE))


# -- a reason, and a hold nobody decides ---------------------------------------------------------


@given('a price change waits for approval on "{route:QText}" in "{environment:QText}"')
def step_price_change_waits(context, route, environment):
    assert route == TILLS, "the project's prices go to %r" % TILLS
    _price_change_waits(context, environment)


@given('a price change waits for approval on "{route:QText}" in the protected "{environment:QText}"')
def step_price_change_waits_protected(context, route, environment):
    assert route == TILLS, "the project's prices go to %r" % TILLS
    _price_change_waits(context, environment, protected=True)


@given('a delete waits for approval on "{route:QText}" in "{environment:QText}"')
def step_delete_waits(context, route, environment):
    assert route == TILLS, "the project's prices go to %r" % TILLS
    _tills_of(context, environment, 2)
    context.price_project.delete_items(STORE, 1)
    context.price_project.deliver()
    _ok(context.approvals.deletes_wait(route, 1))


@when("an approver approves it without a reason")
def step_approves_without_reason(context):
    context.decision = context.approvals.decide(context.approvals.only_hold(TILLS), dc.APPROVE)


@when("an approver rejects it without a reason")
def step_rejects_without_reason(context):
    context.decision = context.approvals.decide(context.approvals.only_hold(TILLS), dc.REJECT)


@then("the decision is taken")
def step_decision_taken(context):
    assert context.decision.exit_code == 0, "the decision was refused: %r" % context.decision
    _ok(context.approvals.nothing_waits(TILLS))


@then("the decision is refused, asking for a reason")
def step_decision_refused(context):
    _ok(context.approvals.refused_for_a_reason(context.decision))
    context.approvals.only_hold(TILLS)  # fails when the hold no longer waits


@when("{days:d} days pass")
def step_days_pass(context, days):
    """The prices are delivered again after them, so that a hold nobody answered has its chance to go."""
    context.approvals.days_pass(days)
    context.price_project.deliver()


@then("the hold is marked as waiting too long")
def step_hold_waiting_too_long(context):
    _ok(context.approvals.waiting_too_long(TILLS))


# -- an approver's token looks at a hold ------------------------------------------------------------


# -- part of a hold is decided -------------------------------------------------------------------------
