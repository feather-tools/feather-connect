"""Steps of the record-sync capability (issue #208): the shop's orders synced by their ids on the dataset's
Sync by ID page (pages/sync_pages.py), through the API and with `fcon datasets refresh`
(pages/record_sync.py), with and without a force push, and what the routes, the scenario's database and the
audit log hold afterwards.

The dataset itself is given by events_and_readiness_steps.py (the orders delivered to the routes "warehouse"
and "crm"), or by several_triggers_steps.py (polled orders that also take the shop's webhook); a paused route
by deliveries_steps.py; what the warehouse holds by events_and_readiness_steps.py.

Every quoted value is a Name: text with no quote in it."""

from behave import given, then, when

from pages import delivery_project as dp

FIRST_OF_TOO_MANY, LAST_OF_TOO_MANY = 1001, 1101


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _sync(context):
    return context.record_sync


def _page(context):
    return context.sync_page


def _dataset(context):
    return _sync(context).dataset


def _on_the_page(context, ids, **force):
    """The ids synced on the dataset's page, by the operator, once the engine runs."""
    for order_id in ids:
        _sync(context).note_sent(order_id)
    _sync(context).ready()
    _page(context).sync(_dataset(context), ids, **force)


# -- what the hub and the shop's system hold ------------------------------------------------------------


@given('the hub holds order {order_id:d}, status "{status:Name}", and the shop\'s system now has it as "{now:Name}"')
def step_hub_holds_shop_changed(context, order_id, status, now):
    _sync(context).hub_holds(order_id, status)
    _sync(context).shop_now_has(order_id, now)


@given('the hub holds order {order_id:d}, status "{status:Name}", as the shop\'s system does')
def step_hub_holds_as_shop(context, order_id, status):
    _sync(context).hub_holds(order_id, status)


@given('the hub holds order {order_id:d}, status "{status:Name}", which the shop\'s system no longer has')
def step_hub_holds_shop_forgot(context, order_id, status):
    _sync(context).hub_holds(order_id, status)
    _sync(context).shop_no_longer_has(order_id)


@given('the hub holds order {order_id:d}, status "{status:Name}", and the shop\'s system fails when asked for it')
def step_hub_holds_shop_fails(context, order_id, status):
    _sync(context).hub_holds(order_id, status)
    _sync(context).shop_fails_on(order_id)


@given("neither the hub nor the shop's system has order {order_id:d}")
def step_neither_has(context, order_id):
    """Nothing to arrange: the hub and the shop's system start empty."""


@given('the user synced order {order_id:d}, which was answered "changed and sent"')
def step_user_synced(context, order_id):
    _sync(context).hub_holds(order_id, "paid")
    _sync(context).shop_now_has(order_id, "shipped")
    _on_the_page(context, [order_id])
    _ok(_page(context).changed_problem(order_id, [dp.WAREHOUSE, dp.CRM]))


# -- syncing on the dataset's page --------------------------------------------------------------------


@when("the user syncs order {order_id:d} on the dataset's page")
def step_sync_on_page(context, order_id):
    _on_the_page(context, [order_id])


@when("the user syncs the orders {first:d} to {last:d} on the dataset's page")
def step_sync_many_on_page(context, first, last):
    _on_the_page(context, list(range(first, last + 1)))


@when('the user force pushes order {order_id:d} to the warehouse only, because "{reason:Name}"')
def step_force_push_warehouse_only(context, order_id, reason):
    _on_the_page(context, [order_id], force=True, routes=[dp.WAREHOUSE], reason=reason)
    context.force_reason = reason


@when('the user force pushes order {order_id:d} to the warehouse, because "{reason:Name}"')
def step_force_push_warehouse(context, order_id, reason):
    step_force_push_warehouse_only(context, order_id, reason)


@when("the user force pushes order {order_id:d} without a reason")
def step_force_push_no_reason(context, order_id):
    _on_the_page(context, [order_id], force=True)


@when("the user's sync of order {order_id:d} is sent twice, as a reload of the page would")
def step_sync_sent_twice(context, order_id):
    _sync(context).ready()
    _page(context).sync_sent_twice(_dataset(context), order_id)


@when("the user opens the dataset's syncs")
def step_open_syncs(context):
    _page(context).open_syncs(_dataset(context))


# -- syncing from the command line and through the API ----------------------------------------------------


@when("the user syncs order {order_id:d} with the command line")
def step_sync_command(context, order_id):
    _sync(context).command_sync(order_id)


@when("a program syncs order {order_id:d} through the API with an operator's token")
def step_sync_api(context, order_id):
    _sync(context).sync_as_operator(order_id)


@when("a viewer syncs order {order_id:d} through the API")
def step_sync_api_viewer(context, order_id):
    _sync(context).sync_as_viewer(order_id)


# -- the answers --------------------------------------------------------------------------------------


@then('order {order_id:d} is answered "changed and sent", to the warehouse and the crm')
def step_answered_changed(context, order_id):
    _ok(_page(context).changed_problem(order_id, [dp.WAREHOUSE, dp.CRM]))


@then('order {order_id:d} is answered "changed and sent", to the warehouse')
def step_answered_changed_warehouse(context, order_id):
    _ok(_page(context).changed_problem(order_id, [dp.WAREHOUSE]))


@then('order {order_id:d} is answered "changed and sent", to the crm, and waiting on the paused warehouse')
def step_answered_changed_paused(context, order_id):
    _ok(_page(context).changed_but_paused_problem(order_id, dp.CRM, dp.WAREHOUSE))


@then('order {order_id:d} is answered "no change"')
def step_answered_no_change(context, order_id):
    _ok(_page(context).no_change_problem(order_id))


@then('order {order_id:d} is answered "no change", sent again to the warehouse')
def step_answered_sent_again(context, order_id):
    _ok(_page(context).sent_again_to_problem(order_id, dp.WAREHOUSE))


@then('order {order_id:d} is answered "not found", now deleted because the hub held it')
def step_answered_deleted(context, order_id):
    _ok(_page(context).deleted_problem(order_id))


@then('order {order_id:d} is answered "not found"')
def step_answered_not_found(context, order_id):
    _ok(_page(context).not_found_problem(order_id))


@then('order {order_id:d} is answered "waiting", saying the source failed and it is tried again')
def step_answered_waiting(context, order_id):
    _ok(_page(context).waiting_after_failure_problem(order_id))


@then("order {order_id:d} waits for approval on the warehouse, and the warehouse is not sent it yet")
def step_waits_for_approval(context, order_id):
    _ok(_page(context).waits_for_approval_problem(order_id, dp.WAREHOUSE))
    _ok(_sync(context).nothing_more_sent_problem(dp.WAREHOUSE, order_id))


@then('the command answers order {order_id:d} "changed and sent", to the warehouse and the crm')
def step_command_answers_changed(context, order_id):
    _ok(_sync(context).command_changed_problem(order_id, [dp.WAREHOUSE, dp.CRM]))


@then('the API answers order {order_id:d} "changed and sent", to the warehouse and the crm')
def step_api_answers_changed(context, order_id):
    _ok(_sync(context).api_changed_problem(order_id, [dp.WAREHOUSE, dp.CRM]))


# -- refusals -----------------------------------------------------------------------------------------


@then("the sync is refused, saying to give at most 100 ids and split the list")
def step_refused_too_many(context):
    _ok(_page(context).refused_at_most_100_problem())


@then("the sync is refused, saying a force push needs a reason")
def step_refused_no_reason(context):
    _ok(_page(context).refused_needs_a_reason_problem())


@then("the sync is refused, saying it needs a dataset fed by events whose source fetches by id")
def step_refused_not_offered(context):
    _ok(_sync(context).not_offered_problem())


@then("the sync is refused, as the viewer may not sync records")
def step_refused_viewer(context):
    _ok(_sync(context).not_allowed_problem())


# -- what the routes were sent ------------------------------------------------------------------------


@then("nothing more is sent to the warehouse")
def step_nothing_more_sent(context):
    _ok(_sync(context).nothing_more_sent_problem(dp.WAREHOUSE, _the_order(context)))


@then("nothing is sent to the warehouse")
def step_nothing_sent(context):
    _ok(_sync(context).nothing_sent_problem(dp.WAREHOUSE, _the_order(context)))


@then("the warehouse no longer holds order {order_id:d}")
def step_no_longer_holds(context, order_id):
    _ok(_sync(context).deleted_problem(order_id, dp.WAREHOUSE))


@then("the warehouse is sent order {order_id:d} again, and the crm is not")
def step_sent_again_not_crm(context, order_id):
    _ok(_sync(context).sent_again_only_to_problem(order_id, dp.WAREHOUSE, dp.CRM))


def _the_order(context):
    """The one order the scenario synced."""
    synced = {order_id for _route, order_id in _sync(context).sent_before}
    assert len(synced) == 1, "the scenario synced %r, not one order" % sorted(synced)
    return synced.pop()


# -- what the dataset and the audit log keep -------------------------------------------------------------


@then("the dataset has no sync")
def step_no_sync(context):
    _ok(_sync(context).no_sync_problem())


@then("the dataset has one sync of order {order_id:d}")
def step_one_sync(context, order_id):
    _ok(_page(context).sent_again_problem())
    _ok(_sync(context).one_sync_problem(order_id))


@then("the audit log keeps who synced order {order_id:d}")
def step_audit_who(context, order_id):
    _ok(_sync(context).synced_by_problem(order_id, _page(context).user_name()))


@then("the audit log keeps the force push with its reason")
def step_audit_force_push(context):
    _ok(_sync(context).force_push_kept_problem(_the_order(context), context.force_reason))


@then("the audit log keeps the refusal")
def step_audit_refusal(context):
    _ok(_sync(context).refusal_kept_problem())


# -- the syncs made -----------------------------------------------------------------------------------


@then("the sync of order {order_id:d} is listed, by the user, with one changed")
def step_sync_listed(context, order_id):
    _ok(_page(context).listed_problem(order_id))


@then("it leads to order {order_id:d}'s answer")
def step_leads_to_answer(context, order_id):
    _page(context).open_listed(order_id)
    _ok(_page(context).changed_problem(order_id, [dp.WAREHOUSE, dp.CRM]))
