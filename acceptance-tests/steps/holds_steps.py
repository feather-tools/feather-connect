"""Steps of the server-commands capability for holds: an approver's token
lists, approves and rejects holds with `fcon holds`; a token without the
right, or whose user is not an approver, is refused (pages/delivery_commands.py,
on an environment of pages/server_commands.py). The scenario's project and
reads come from the deliveries steps."""

from behave import given, then, when

from pages import delivery_commands as dc


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- tokens ------------------------------------------------------------------------


@given('an administrator has made the token "{token:Name}" for the approver "{user:Name}" with the {role:Name} role '
       'and the right to decide holds on "{environment:Name}"')  # fmt: skip
def step_approvers_token_with_right(context, token, user, role, environment):
    context.server_commands.start(environment)
    context.deliveries.make_token(token, user, role, approver_user=True, right=True)


@given('an administrator has made the token "{token:Name}" for the approver "{user:Name}" with the {role:Name} role '
       'on "{environment:Name}"')  # fmt: skip
def step_approvers_token_without_right(context, token, user, role, environment):
    context.server_commands.start(environment)
    context.deliveries.make_token(token, user, role, approver_user=True, right=False)


@given('an administrator has made the token "{token:Name}" for the {role:Name} "{user:Name}", who is not an approver, '
       'with the right to decide holds on "{environment:Name}"')  # fmt: skip
def step_non_approvers_token_with_right(context, token, role, user, environment):
    context.server_commands.start(environment)
    context.deliveries.make_token(token, user, role, approver_user=False, right=True)


# -- deciding --------------------------------------------------------------------------


@when('the user lists the holds of "{environment:Name}" with that token, and approves the hold on version '
      '{version:d}, saying "{reason:Name}"')  # fmt: skip
def step_lists_and_approves(context, environment, version, reason):
    assert environment == context.server_commands.environment, "the scenario's environment is not %s" % environment
    context.deliveries.holds(context.deliveries.scenario_token)
    answer = context.deliveries.decide(dc.APPROVE, version, reason, listed_with_token=True)
    assert answer.exit_code == 0, "the hold was not approved: %r" % answer


@when('the user rejects the hold on version {version:d} with that token, saying "{reason:Name}"')
def step_rejects_with_token(context, version, reason):
    answer = context.deliveries.decide(dc.REJECT, version, reason, listed_with_token=True)
    assert answer.exit_code == 0, "the hold was not rejected: %r" % answer


@when('the user approves the hold on version {version:d} with that token, saying "{reason:Name}"')
def step_approves_with_token(context, version, reason):
    context.deliveries.decide(dc.APPROVE, version, reason)


# -- what came of it ---------------------------------------------------------------------


def _decided(context, version, state, user, reason):
    hold, shown = context.deliveries.hold(version)
    decided = (hold.get("state"), user in (hold.get("decided_by") or ""), hold.get("reason"))
    assert decided == (state, True, reason), "expected %s by %s, saying %r; %s" % (state, user, reason, shown)


@then('the hold on version {version:d} is approved by "{user:Name}", saying "{reason:Name}"')
def step_hold_approved(context, version, user, reason):
    _decided(context, version, dc.APPROVED, user, reason)


@then('the hold on version {version:d} is rejected by "{user:Name}", saying "{reason:Name}"')
def step_hold_rejected(context, version, user, reason):
    _decided(context, version, dc.REJECTED, user, reason)


@then("the hold on version {version:d} is still waiting")
def step_hold_still_waiting(context, version):
    hold, shown = context.deliveries.hold(version)
    assert hold.get("state") == dc.STILL_WAITING, shown


@then("the command fails, saying deciding holds needs the right to decide holds")
def step_fails_needing_right(context):
    _ok(context.deliveries.holds_refused(dc.NEEDS_THE_RIGHT))


# -- a page at a time ------------------------------------------------------------------


@given('{count:d} holds wait on "{environment:Name}"')
def step_holds_wait(context, count, environment):
    context.server_commands.start(environment)
    context.listed_holds = {"made": context.deliveries.holds_wait(count)}


@when('a program lists the holds of "{environment:Name}" with that token, then the next page')
def step_lists_two_pages(context, environment):
    assert environment == context.server_commands.environment, "the scenario's environment is not %s" % environment
    token = context.deliveries.scenario_token
    first = context.deliveries.holds_page(token)
    assert first[1], "the first page says no next page; %r" % (first,)
    context.listed_holds.update(first=first, second=context.deliveries.holds_page(token, first[1]))


def _ids(page):
    return [each["id"] for each in page[0]]


@then("the first answer gives the {count:d} oldest holds and where the next page starts")
def step_first_page(context, count):
    listed = context.listed_holds
    assert _ids(listed["first"]) == listed["made"][:count], "expected the %d oldest; %r" % (count, listed["first"])
    assert listed["first"][1], "the first page says no next page"


@then("the second answer gives the other {count:d}, and no next page")
def step_second_page(context, count):
    listed = context.listed_holds
    assert _ids(listed["second"]) == listed["made"][-count:], "expected the other %d; %r" % (count, listed["second"])
    assert listed["second"][1] is None, "the second page names a next one: %r" % listed["second"][1]
