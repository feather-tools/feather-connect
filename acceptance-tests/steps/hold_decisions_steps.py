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


@given('item {item:d} waits for approval on the route "{route:QText}" of "{environment:QText}", its price moving from '
       "{before:TillPrice} to {after:TillPrice}")  # fmt: skip
def step_item_waits_on_environment(context, item, route, environment, before, after):  # noqa: PLR0913 - the words' parts
    asked = (item, route, before, after)
    assert asked == (FIRST_ITEM, TILLS, EARLIER_PRICE, HELD_PRICE), "the step's setup is of another change: %r" % (asked,)
    _price_change_waits(context, environment)


@given('an administrator has made the token "{token:QText}" for the approver "{user:QText}", who may see personal data, '
       'with the right to decide holds on "{environment:QText}"')  # fmt: skip
def step_token_seeing_personal_data(context, token, user, environment):
    context.server_commands.start(environment)
    context.deliveries.make_token(token, user, dc.OPERATOR, approver_user=True, right=True, personal_data=True)


@given('an administrator has made the token "{token:QText}" for the approver "{user:QText}", who may not see personal '
       'data, with the right to decide holds on "{environment:QText}"')  # fmt: skip
def step_token_not_seeing_personal_data(context, token, user, environment):
    context.server_commands.start(environment)
    context.deliveries.make_token(token, user, dc.OPERATOR, approver_user=True, right=True)


@when("the user looks at that hold with that token")
def step_looks_at_hold(context):
    hold = context.approvals.only_hold(TILLS)
    token = context.deliveries.scenario_token
    context.changes_seen = context.approvals.changes_seen(hold, token)
    context.hold_printed = context.approvals.printed(hold, token)


@then("the user sees item {item:d} at {now:TillPrice} now and at {price:TillPrice} if approved, held because its price "
      "moves more than {percent:d}%")  # fmt: skip
def step_sees_change(context, item, now, price, percent):  # noqa: PLR0913 - the words' parts
    why = "price moves from %s to %s, more than %d%%" % (now, price, percent)
    _ok(context.approvals.sees_price_change(context.changes_seen, str(item), (now, price), why))


@then("the user sees that item {item:d} waits because its price moves more than {percent:d}%")
def step_sees_rule_only(context, item, percent):
    assert percent == PERCENT, "the route's rule is of %d%%" % PERCENT
    seen = [(change.key, change.rule) for change in context.changes_seen]
    assert seen == [(str(item), rules.PRICE_MOVES)], "the user sees %r" % context.changes_seen


@then("the user sees neither price")
def step_sees_neither_price(context):
    shown = [price for price in (EARLIER_PRICE, HELD_PRICE) if price in context.hold_printed]
    assert not shown, "the user sees %r in: %s" % (shown, context.hold_printed)
    _ok(context.approvals.sees_no_values(context.changes_seen))


# -- part of a hold is decided -------------------------------------------------------------------------


@given('a hold on the route "{route:QText}" of "{environment:QText}" with {prices:d} price changes and {deletes:d} deletes')
def step_hold_with_prices_and_deletes(context, route, environment, prices, deletes):
    assert route == TILLS, "the project's prices go to %r" % TILLS
    project = context.price_project
    _tills_of(context, environment, prices + deletes)
    project.delete_items(STORE, deletes)
    changed = sorted(project.stores[STORE])
    deleted = [price.item for price in project.removed]
    for item in changed:
        project.change_item(STORE, item, price=HELD_PRICE)
    project.deliver()
    context.approvals.only_hold(route)
    _ok(context.approvals.records_waiting(route, [str(item) for item in (*changed, *deleted)]))


@when("the user approves the hold's price changes with that token")
def step_approves_price_changes(context):
    context.approvals.approve_rule(TILLS, rules.PRICE_MOVES, context.deliveries.scenario_token)


@then('the {count:d} price changes are approved by "{user:QText}"')
def step_price_changes_approved_by(context, count, user):
    released = context.audit_log.records_released_by(context.deliveries.scenario_token, user)
    assert len(released) == count, "%d waiting records were released by a token of %s: %r" % (
        len(released), user, released)  # fmt: skip


@then("the {count:d} deletes still wait")
def step_the_deletes_still_wait(context, count):
    _ok(context.approvals.deletes_wait(TILLS, count))


# -- how much a hold holds ------------------------------------------------------------------------------


@given('a hold on the route "{route:QText}" of "{environment:QText}" with {prices:d} price changes, {new:d} new items '
       "and {deletes:d} deletes")  # fmt: skip
def step_hold_with_new_items(context, route, environment, prices, new, deletes):  # noqa: PLR0913 - the words' parts
    assert route == TILLS, "the project's prices go to %r" % TILLS
    project = context.price_project
    _tills_of(context, environment, prices + deletes)
    context.approvals.hold_in_words(TILLS, "any new item")
    project.delete_items(STORE, deletes)
    for item in sorted(project.stores[STORE]):
        project.change_item(STORE, item, price=HELD_PRICE)
    for item in range(FIRST_ITEM + prices + deletes, FIRST_ITEM + prices + deletes + new):
        project.add_item(STORE, item, HELD_PRICE)
    project.deliver()
    context.approvals.only_hold(route)


@when('the user looks at that hold with that token, and approves it as shown, saying "{reason:QText}"')
def step_looks_and_approves_as_shown(context, reason):
    hold = context.approvals.only_hold(TILLS)
    token = context.deliveries.scenario_token
    context.hold_id = hold["id"]
    context.page_shown = context.approvals.shown(hold, token)
    context.hold_printed = context.approvals.printed(hold, token)
    context.decision = context.approvals.approve_as_shown(context.page_shown, reason, token)


def _totals(changes, new, updates, deletes):
    """The totals a hold gives, as `fcon holds show --json` and a decision say them."""
    return {"changes": changes, "new": new, "updates": updates, "deletes": deletes}


def _in_words(changes, new, updates, deletes):
    """The totals as `fcon holds` prints them."""
    return "%d change(s) in all: %d new, %d update(s) and %d delete(s)" % (changes, new, updates, deletes)


@then("the user sees {shown:d} changes on the first of {pages:d} pages, of {changes:d} in all: {new:d} new, "
      "{updates:d} updates and {deletes:d} deletes")  # fmt: skip
def step_sees_totals(context, shown, pages, changes, new, updates, deletes):  # noqa: PLR0913 - the words' parts
    page = context.page_shown
    seen = (len(page["changes"]), page["totals"])
    assert seen == (shown, {**_totals(changes, new, updates, deletes), "pages": pages}), "the page gives %r" % (seen,)
    words = _in_words(changes, new, updates, deletes)
    assert words in context.hold_printed and "on %d page(s)" % pages in context.hold_printed, (
        "the page does not say %r on %d page(s): %s" % (words, pages, context.hold_printed))  # fmt: skip


@then("the user is told {changes:d} changes were approved: {new:d} new, {updates:d} updates and {deletes:d} deletes")
def step_told_totals_approved(context, changes, new, updates, deletes):
    answer = context.decision
    assert answer.exit_code == 0, "the approval was refused: %r" % answer
    said = answer.json()["hold"]
    totals = {name: value for name, value in said["totals"].items() if name != "pages"}  # a decision has no pages
    assert (said["state"], totals) == ("approved", _totals(changes, new, updates, deletes)), (
        "the approval says %r" % said)  # fmt: skip


@then("the audit record of the approval says {changes:d} changes: {new:d} new, {updates:d} updates and "
      "{deletes:d} deletes")  # fmt: skip
def step_audit_says_totals(context, changes, new, updates, deletes):
    recorded = context.audit_log.hold_decided_totals(context.hold_id)
    assert recorded == _totals(changes, new, updates, deletes), "the audit record says %r" % (recorded,)
