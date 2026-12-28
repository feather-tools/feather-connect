"""Steps of what waits on a route: its choices ticked and unticked, its rules made, tried and saved; and of what a
delivery sent (pages/waits_pages.py), on the
environment `fcon data deliver` calls, whose prices go to the tills (pages/price_project.py).

What the tills hold, and "item ... has changed to ... and the prices were delivered", are the steps of
approvals_steps.py and hold_pages_steps.py, the first of which registers QText and TillPrice (a quoted value, and a
price); "an operator is signed in to the dashboard" is connection_pages_steps.py's."""

from behave import given, register_type, then, when
from parse import with_pattern

from pages.connection_pages import OPERATOR
from pages.waits_pages import CHOICES


@with_pattern(r"\d+(?:\.\d+)?%")
def _percent(text):
    """A percentage as the words write it, such as 30%."""
    return text


@with_pattern("|".join(CHOICES))
def _choice(text):
    """A choice an operator ticks, in the spec's words: 'every delete'."""
    return text


register_type(WPercent=_percent, WChoice=_choice)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


@given("an operator who may see personal data is signed in to the dashboard")
def step_operator_who_may_see_signed_in(context):
    context.dashboard.sign_in_operator()
    context.server_commands.may_see_personal_data(OPERATOR[0])


# -- the choices ticked ----------------------------------------------------------------------------


@given('the operator has ticked {choice:WChoice} on the page of "{route:QText}"')
@when('the operator ticks {choice:WChoice} on the page of "{route:QText}"')
def step_operator_ticks(context, choice, route):
    context.waits_route = context.price_project.full_name(route)
    context.what_waits_page.tick(context.waits_route, choice)


@when("the operator unticks {choice:WChoice} there")
def step_operator_unticks(context, choice):
    context.what_waits_page.untick(choice)


@when('the operator opens what waits on "{route:QText}"')
def step_operator_opens_what_waits(context, route):
    context.waits_route = context.price_project.full_name(route)
    context.what_waits_page.open(context.waits_route)


@then("the page shows {choice:WChoice} unticked, as the flow's own")
def step_page_shows_unticked(context, choice):
    _ok(context.what_waits_page.unticked_as_flows_problem(choice))


@then("the page shows every choice unticked but {choice:WChoice}")
def step_page_shows_only_ticked(context, choice):
    _ok(context.what_waits_page.only_ticked_problem(choice))


@then("the page says {choice:WChoice} can't be unticked, because the flow requires it")
def step_page_says_required(context, choice):
    _ok(context.what_waits_page.required_problem(choice))


# -- a rule made with the rule maker ----------------------------------------------------------------


@when("the operator makes a rule there for a price that changes by more than {limit:WPercent}")
def step_operator_makes_price_rule(context, limit):
    context.what_waits_page.try_price_limit(context.waits_route, limit)
    context.what_waits_page.save()


# -- a limit tried, then saved ----------------------------------------------------------------------


@when('the operator tries a limit of {limit:WPercent} on the price of "{route:QText}" on its page')
def step_operator_tries_limit(context, limit, route):
    context.tried_limit = (context.price_project.full_name(route), limit)
    context.what_waits_page.try_price_limit(*context.tried_limit)


@then("the page says the rule would have held {count:d} change of the last 7 days")
def step_page_says_would_have_held(context, count):
    _ok(context.what_waits_page.would_have_held_problem(count))


@then("nothing is saved")
def step_nothing_is_saved(context):
    _ok(context.what_waits_page.saved_nothing_problem(context.tried_limit[0]))


@when("the operator saves that limit")
def step_operator_saves_limit(context):
    context.what_waits_page.save()


@then("the page of the route shows the limit from the operator, with who and when")
def step_route_shows_operators_limit(context):
    _ok(context.what_waits_page.shows_operators_limit_problem(*context.tried_limit))


# -- what a delivery sent ---------------------------------------------------------------------------


@when('the operator opens that delivery from the page of the route "{route:QText}"')
def step_operator_opens_that_delivery(context, route):
    """The delivery of the change the words made, the second of the slice: the first gave the tills their items."""
    context.route_page.open_delivery(context.price_project.full_name(route), 2)


@then("the page shows the price of item {item:d} going from {before:TillPrice} to {price:TillPrice}, with nothing to "
      "approve")  # fmt: skip
def step_page_shows_price_went(context, item, before, price):
    _ok(context.what_was_sent.price_went_problem(item, before, price))
    decisions = context.what_was_sent.offers_a_decision()
    assert not decisions, "the page offers %r" % decisions
