"""Steps of the dashboard's Holds pages (approvals): the holds, a hold's changes, its groups, and its decision
confirmed (pages/hold_pages.py), on the environment `fcon holds` calls, whose prices go to the tills
(pages/price_project.py).

What the tills hold, the route's rules, "40 deletes ... wait" and what still waits are the steps of
approvals_steps.py, approval_policy_steps.py and waiting_changes_steps.py. QText and TillPrice (a quoted value,
and a price) are registered by the first."""

from behave import given, then, when

from pages.connection_pages import OPERATOR
from pages.price_project import DEPARTMENT, TILLS


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- who is signed in ------------------------------------------------------------------------------


def _sign_in_approver(context, personal_data):
    """An operator given the right to decide holds, and to see personal data or not, on the environment's dashboard."""
    context.approvals.deliveries.environment()  # started before the dashboard, which is its own
    context.dashboard.sign_in_approver()
    if personal_data:
        context.server_commands.may_see_personal_data(OPERATOR[0])


@given("an approver who may see personal data is signed in to the dashboard")
def step_approver_signed_in(context):
    _sign_in_approver(context, personal_data=True)


@given("an approver who may not see personal data is signed in to the dashboard")
def step_approver_without_personal_data_signed_in(context):
    _sign_in_approver(context, personal_data=False)


@given("an approver who may see personal data is signed in to the dashboard, the server slow to answer")
def step_approver_signed_in_slow(context):
    _sign_in_approver(context, personal_data=True)
    context.hold_pages.server_slow()


# -- the prices that wait ---------------------------------------------------------------------------


@given("item {item:d} of store {store:d} has changed to {price:TillPrice} and the prices were delivered")
def step_item_has_changed(context, item, store, price):
    context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


@given("items {first:d} and {second:d} of store {store:d} have changed to {price:TillPrice} and the prices were "
       "delivered")  # fmt: skip
def step_items_have_changed(context, first, second, store, price):
    for item in (first, second):
        context.price_project.change_item(store, item, price=price)
    context.price_project.deliver()


@given('{count:d} deletes of store {store:d} and a price of {price:TillPrice} for item {item:d} wait in one hold on '
       '"{route:QText}"')  # fmt: skip
def step_deletes_and_price_wait(context, count, store, price, item, route):
    context.price_project.change_item(store, item, price=price)
    context.price_project.delete_items(store, count)
    context.price_project.deliver()
    removed = [str(each.item) for each in context.price_project.removed]
    context.approvals.only_hold(route)
    _ok(context.approvals.records_waiting(route, [str(item), *removed]))


@given('the flow titles an item on "{route:QText}" by its name, "{name:QText}"')
def step_titled_by_name(context, route, name):
    """The first item of the list, the one the words name, gets that name with its next change."""
    assert route == TILLS, "the project's prices go to %r, not %r" % (TILLS, route)
    (store,) = context.price_project.stores
    context.price_project.title_by_name(min(context.price_project.stores[store]), name)


@when("the prices are delivered")
def step_prices_delivered(context):
    context.price_project.deliver()


# -- the list, and who may see it -------------------------------------------------------------------


@when("the approver opens the Holds page")
@when("the operator opens the Holds page")
def step_open_holds(context):
    context.opened = context.hold_pages
    context.hold_pages.open()


@then("the operator is refused the page")
def step_operator_refused(context):
    _ok(context.opened.refused_problem())


@then("an approval of the hold the operator sends is refused")
def step_approval_refused(context):
    """Sent without the page's button; the hold still waits afterwards."""
    _ok(context.hold_pages.approval_refused_problem(TILLS))
    context.approvals.only_hold(TILLS)


@then('it lists the hold of store {store:d} on "{route:QText}", with {count:d} changes, because they '
      '"{reason:QText}"')  # fmt: skip
def step_lists_hold(context, store, route, count, reason):
    _ok(context.hold_pages.lists_problem(store, route, count, reason))


# -- a hold --------------------------------------------------------------------------------------------


@when('the approver opens the hold on "{route:QText}"')
def step_open_hold(context, route):
    context.hold_pages.open_hold(route)


@then('the page says {count:d} change waits to go to "{route:QText}"')
def step_says_what_waits(context, count, route):
    _ok(context.hold_pages.opens_with_problem(count, route))


@then("it shows the price of item {item:d} going from {now:TillPrice} to {price:TillPrice}, {moved}")
def step_shows_price_moving(context, item, now, price, moved):
    context.price_shown = (now, price)
    _ok(context.hold_pages.price_moves_problem(item, now, price, moved))


@then("opening item {item:d} shows what the source has, what would be sent and what the tills have")
def step_opening_shows_sides(context, item):
    _ok(context.hold_pages.opened_problem(item, *context.price_shown))


@then("the page shows that item {item:d} waits, and which rule holds it")
def step_shows_item_and_rule(context, item):
    _ok(context.hold_pages.waits_by_rule_problem(item))


@then("neither {first:TillPrice} nor {second:TillPrice} is anywhere on the page")
def step_no_price_on_page(context, first, second):
    shown = context.hold_pages.values_shown([first, second])
    assert not shown, "the pages answered hold %r" % shown


@then('the change of item {item:d} is titled "{title:QText}"')
def step_change_titled(context, item, title):
    _ok(context.hold_pages.titled_problem(item, title))


# -- deciding -------------------------------------------------------------------------------------------


@when('the approver groups the hold on "{route:QText}" by department and approves "{department:QText}"')
def step_approve_department(context, route, department):
    """The route's group field is the department, which the operator says first: the words name no other."""
    context.approvals.group_is(route, DEPARTMENT)
    context.hold_pages.approve_department(route, department)


@when("the approver starts to approve the whole hold")
def step_start_to_approve(context):
    context.hold_pages.start_to_approve(TILLS)


@then("the confirmation offers to send {changes:d} change, and the {deletes:d} deletes on their own")
def step_confirmation_offers(context, changes, deletes):
    _ok(context.hold_pages.offers_problem(changes, deletes))


@when("the approver confirms the change alone, and the prices are delivered")
def step_confirm_change(context):
    context.hold_pages.send(1)
    context.price_project.deliver()


@when('the approver double-clicks the confirmation of the hold on "{route:QText}"')
def step_double_click(context, route):
    context.hold_pages.double_click_send(route)


@then('the hold on "{route:QText}" is approved once')
def step_approved_once(context, route):
    _ok(context.approvals.nothing_waits(route))
    _ok(context.hold_pages.approved_once_problem())
