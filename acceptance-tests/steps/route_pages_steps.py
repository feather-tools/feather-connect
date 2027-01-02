"""Steps of the dashboard's Routes pages (deliveries, and a route's settings of catalog-and-settings): the
routes, a route's deliveries, set-aside records and settings, and a delivery (pages/route_pages.py), on the
scenario's own dashboard, over the project's orders delivered to the warehouse (deliveries_steps.py).

Who is signed in is in connection_pages_steps.py; "the viewer is refused the page", which checks the page the
viewer opened last (`context.opened`), in package_pages_steps.py. A RouteName is a quoted name of one of the
project's routes; RText is a quoted value without a quote."""

import parse
from behave import given, register_type, then, when

from pages.connection_pages import SECOND_OPERATOR
from pages.delivery_project import ASKS_TO_TRY_AGAIN, UNDO_REFUSED
from support.world import THE_USER


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


register_type(RouteName=_text, RText=_text)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _full(context, route):
    """The route's full name, as the pages show it."""
    return context.delivery_project.full_name(route)


# -- the pages opened ---------------------------------------------------------------------------------


@when("the viewer opens the Routes page")
@when("the operator opens the Routes page")
def step_open_routes(context):
    context.opened = context.routes_page
    context.routes_page.open()


@when('the operator opens the page of the route "{route:RouteName}"')
def step_open_route(context, route):
    context.route_page.open(_full(context, route))


@when('the operator opens the delivery of version {version:d} from the page of the route "{route:RouteName}"')
def step_open_delivery(context, version, route):
    context.route_page.open_delivery(_full(context, route), version)


# -- pause, resume and switch ----------------------------------------------------------------------------


@when('the operator pauses the route "{route:RouteName}" for 1 hour on its page')
def step_pause(context, route):
    context.route_page.pause_for_an_hour(_full(context, route))


@when('the operator resumes the route "{route:RouteName}" on its page')
def step_resume(context, route):
    context.route_page.resume(_full(context, route))


@when('the operator double-clicks the switch of the route "{route:RouteName}"')
def step_double_click_switch(context, route):
    context.route_page.double_click_switch(_full(context, route))


@then('a pause of the route "{route:RouteName}" the viewer sends is refused')
def step_viewer_pause_refused(context, route):
    """The pause, posted; the route has no value of an operator's afterwards."""
    _ok(context.routes_page.pause_refused_problem(_full(context, route)))
    values, shown = context.catalog.operator_values_shown(_full(context, route))
    assert not values, "the settings an operator set are %r\n%s" % (values, shown)


@then("the page of the route shows it paused for an hour")
def step_shows_paused(context):
    _ok(context.route_page.shows_paused_for_an_hour_problem())


@then("the page of the route shows it on")
def step_shows_on(context):
    _ok(context.route_page.shows_state_problem("on"))


@then('the route "{route:RouteName}" is off, changed once')
def step_off_changed_once(context, route):
    context.route_page.open(_full(context, route))
    _ok(context.route_page.shows_state_problem("off"))
    changes = context.audit_log.setting_changes("on")
    assert changes == ["off"], "the switch was changed %d times: %r" % (len(changes), changes)


# -- the routes and their deliveries -----------------------------------------------------------------------


@then('it lists the route "{route:RouteName}", on, with {count:d} record set aside and its last delivery applied')
def step_lists_route(context, route, count):
    _ok(context.routes_page.lists_problem(_full(context, route), "on", count, "applied"))


@then("it groups {count:d} failed deliveries under one error, saying the warehouse could not be reached")
def step_groups_failed(context, count):
    _ok(context.route_page.groups_failed_problem(count))


@then("choosing that error lists those {count:d} deliveries")
def step_choosing_the_error(context, count):
    context.route_page.choose_the_error()
    _ok(context.route_page.lists_failed_problem(count))


@then("it groups {count:d} delivery being tried again under one error, saying the warehouse asks to be tried again")
def step_groups_retrying(context, count):
    _ok(context.route_page.groups_retrying_problem(count))


# -- a delivery's page ------------------------------------------------------------------------------------


def _on_its_page(context, version):
    """Opens the warehouse's delivery of that version from its route's page; the delivery's page is pressed next."""
    context.route_page.open_delivery(_full(context, "warehouse"), version)
    context.pressed = context.delivery_page


@when("the operator skips the delivery of version {version:d} on its page without a reason")
def step_skip_without_reason(context, version):
    _on_its_page(context, version)
    context.delivery_page.skip("")


@when('the operator skips the delivery of version {version:d} on its page, saying "{reason:RText}"')
def step_skip(context, version, reason):
    _on_its_page(context, version)
    context.delivery_page.skip(reason)


@when('the operator supersedes the delivery of version {version:d} by version {later:d} on its page, saying '
      '"{reason:RText}"')  # fmt: skip
def step_supersede(context, version, later, reason):
    _on_its_page(context, version)
    context.delivery_page.supersede(later, reason)


@when("the operator gives up the undo of version {version:d} on its page without a reason")
def step_give_up_without_reason(context, version):
    _on_its_page(context, version)
    context.delivery_page.give_up_undo("")


@when('the operator gives up the undo of version {version:d} on its page, saying "{reason:RText}"')
def step_give_up(context, version, reason):
    _on_its_page(context, version)
    context.delivery_page.give_up_undo(reason)


@when('the warehouse takes undos again, and the operator tries the undo of version {version:d} again on its page, '
      'saying "{reason:RText}", and delivers to the warehouse')  # fmt: skip
def step_undo_again(context, version, reason):
    context.delivery_project.take_undos()
    _on_its_page(context, version)
    context.delivery_page.undo_again(reason)
    context.deliveries.deliver_to_warehouse()


@then("the page of the delivery shows its undo stuck, saying the warehouse refused it")
def step_shows_undo_stuck(context):
    _on_its_page(context, 1)
    _ok(context.delivery_page.shows_undo_stuck_problem(UNDO_REFUSED))
    context.accessibility.check("a stuck undo", context.delivery_page.page)  # its two forms and their warning
    problems = context.accessibility.problems()
    assert not problems, "%d accessibility problem(s):\n  %s" % (len(problems), "\n  ".join(problems))


@then('the page of the delivery shows it applied, saying "{reason:RText}", and that the warehouse may be left half '
      "undone")  # fmt: skip
def step_shows_given_up(context, reason):
    _ok(context.delivery_page.shows_given_up_problem(reason))


@then('the page of the delivery shows it skipped, saying "{reason:RText}"')
def step_shows_skipped(context, reason):
    _ok(context.delivery_page.shows_state_problem("skipped", reason))


@then("the page of the delivery shows it superseded by version {version:d}")
def step_shows_superseded(context, version):
    _ok(context.delivery_page.shows_superseded_by_problem(version))


@then("the page of the delivery shows it retrying after try {tries:d}, saying the warehouse asks to be tried again")
def step_shows_retrying(context, tries):
    _ok(context.delivery_page.shows_retrying_problem(tries, ASKS_TO_TRY_AGAIN))


@then("the page of the delivery shows {attempts:d} attempt, {applied:d} applied and {refused:d} refused")
def step_delivery_counts(context, attempts, applied, refused):
    _ok(context.delivery_page.shows_counts_problem(attempts, applied, refused))


@then('it shows order {order_id:d} refused, saying "{reason:RText}"')
def step_delivery_refused_order(context, order_id, reason):
    _ok(context.delivery_page.shows_refused_problem(order_id, reason))


# -- the set-aside records ------------------------------------------------------------------------------------


@when('the operator double-clicks sending order {order_id:d} again on the page of the route "{route:RouteName}"')
def step_double_click_send_again(context, order_id, route):
    context.deliveries_before = context.deliveries.deliveries(route)
    context.route_page.double_click_send_again(_full(context, route), order_id)


@when('the operator dismisses order {order_id:d} on the page of the route "{route:RouteName}" without a reason')
def step_dismiss_without_reason(context, order_id, route):
    context.route_page.dismiss(_full(context, route), order_id, "")


@when('the operator dismisses order {order_id:d} on the page of the route "{route:RouteName}", saying "{reason:RText}"')
def step_dismiss(context, order_id, route, reason):
    context.route_page.dismiss(_full(context, route), order_id, reason)


@then("the operator is asked for a reason")
def step_asked_for_a_reason(context):
    """On the page pressed last: a delivery's when a step pressed one (`context.pressed`), else a route's."""
    _ok(getattr(context, "pressed", context.route_page).asks_for_a_reason_problem())


@then("the page of the route shows order {order_id:d} being sent again")
def step_shows_being_sent_again(context, order_id):
    _ok(context.route_page.shows_being_sent_again_problem(order_id))


@then('the page of the route shows order {order_id:d} dismissed, saying "{reason:RText}"')
def step_shows_dismissed(context, order_id, reason):
    _ok(context.route_page.shows_dismissed_problem(order_id, reason))


@then('the route "{route:RouteName}" has {count:d} delivery more, waiting')
def step_one_delivery_more(context, route, count):
    before = {each.get("id") for each in context.deliveries_before}
    new = [each for each in context.deliveries.deliveries(route) if each.get("id") not in before]
    states = [each.get("state") for each in new]
    assert states == ["waiting"] * count, "the route has %d deliveries more, %r" % (len(new), states)


# -- the tries ---------------------------------------------------------------------------------------------------


@given('the operator has the tries of the route "{route:RouteName}" open on its page')
def step_tries_open(context, route):
    context.route_page.start_edit_of_tries(_full(context, route))


@given('another operator has set the tries of the route "{route:RouteName}" to "{value:RText}"')
def step_another_has_set_tries(context, route, value):
    """On the route's page, in a browser of their own."""
    context.dashboard.sign_in_another_operator()
    context.route_page.as_person(SECOND_OPERATOR)
    context.route_page.start_edit_of_tries(_full(context, route))
    context.route_page.save_tries(value)
    _ok(context.route_page.shows_operators_tries_problem(value))
    context.route_page.as_person(THE_USER)


@when('the operator changes the tries of the route "{route:RouteName}" on its page to "{value:RText}"')
def step_change_tries(context, route, value):
    context.route_page.start_edit_of_tries(_full(context, route))
    context.route_page.save_tries(value)


@when('the operator gives back the tries of the route "{route:RouteName}" on its page')
def step_give_back_tries(context, route):
    context.route_page.give_back_tries(_full(context, route))


@when('the operator saves the tries "{value:RText}"')
def step_save_tries(context, value):
    context.route_page.save_tries(value)


@then('the page of the route shows the tries "{value:RText}" from the operator, with who and when')
def step_shows_operators_tries(context, value):
    _ok(context.route_page.shows_operators_tries_problem(value))


@then('the page of the route shows the tries "{value:RText}", from the product\'s default')
def step_shows_default_tries(context, value):
    _ok(context.route_page.shows_default_tries_problem(value))


@then("the page of the route says someone else changed the tries since it was read")
def step_tries_changed(context):
    _ok(context.route_page.refused_as_changed_since_read())
