"""Steps of the server-commands capability: an environment of the scenario's
own, its tokens, and the user's `fcon status`, `runs`, `retry` and
`check --env` (pages/server_commands.py).

Every quoted value is a Name: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages import server_commands as sc


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Name=_name)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _server(context):
    """The scenario's environment and server commands."""
    return context.server_commands


# -- Given -----------------------------------------------------------------


@given('an administrator has made the token "{token:Name}" for the user "{user:Name}" with the {role:Name} role on '
       '"{environment:Name}"')  # fmt: skip
def step_token_made(context, token, user, role, environment):
    _server(context).start(environment)
    _server(context).own_token(token, role, user)


@given('an administrator has made the publishing token "{token:Name}" for the user "{user:Name}" on "{environment:Name}"')
def step_publishing_token_made(context, token, user, environment):
    _server(context).start(environment)
    _server(context).own_publishing_token(token, user)


@given('the administrator has made "{user:Name}" a viewer')
def step_user_made_viewer(context, user):
    _server(context).make_viewer(user)


@given('the administrator has disabled "{user:Name}"')
def step_user_disabled(context, user):
    _server(context).disable(user)


@given('the administrator has revoked the token "{token:Name}"')
def step_token_revoked(context, token):
    _server(context).revoke(token)


@given('an administrator made the token "{token:Name}" for the user "{user:Name}" with the {role:Name} role on '
       '"{environment:Name}" to last {days:d} day, {ago:d} days ago')  # fmt: skip
def step_token_made_days_ago(context, token, user, role, environment, days, ago):
    _server(context).start(environment)
    _server(context).add_token(token, role, user, expires_in_days=days)
    _server(context).made_days_ago(token, ago)
    _server(context).use_token(token)


@given('the environment "{environment:Name}" is set to a plain http address on another machine')
def step_plain_http(context, environment):
    _server(context).on_another_machine(environment)


@given('the flow "{flow:Name}" on "{environment:Name}" whose last run failed')
@given('the flow "{flow:Name}" on "{environment:Name}" whose last run failed in its read task')
def step_last_run_failed(context, flow, environment):
    _server(context).last_run_failed(environment, flow)


@given('the flow "{flow:Name}" on "{environment:Name}" whose delivery to "{destination:Name}" failed')
def step_delivery_failed(context, flow, environment, destination):
    _server(context).delivery_failed(environment, flow)


@given('the flow "{flow:Name}" on the protected environment "{environment:Name}" whose delivery to '
       '"{destination:Name}" failed')  # fmt: skip
def step_protected_delivery_failed(context, flow, environment, destination):
    _server(context).delivery_failed(environment, flow, protected=True)


@given("the user has an operator's token for \"{environment:Name}\"")
def step_operators_token(context, environment):
    _server(context).start(environment)
    _server(context).own_token("operator", "operator")


@given("the user has a viewer's token for \"{environment:Name}\"")
def step_viewers_token(context, environment):
    _server(context).start(environment)
    _server(context).own_token("viewer", "viewer")


@given('its connector needs the setting "{setting:Name}", with no value in the code or the project')
def step_connector_needs_setting(context, setting):
    context.project_commands.destination_needs_setting(setting)


@given('an earlier version of "{package:Name}" is on "{environment:Name}", where an operator has set "{setting:Name}" '
       'to "{value:Name}"')  # fmt: skip
def step_earlier_version_with_value(context, package, environment, setting, value):
    assert context.project_commands.folder.name == package, context.project_commands.folder
    _server(context).earlier_version_with_value(environment, setting, value)


# -- When ------------------------------------------------------------------


@when('the user asks for the status of "{environment:Name}" with that token')
def step_status_with_token(context, environment):
    _server(context).status(environment)


@when('the user asks for the status of "{environment:Name}"')
def step_status(context, environment):
    _server(context).status(environment)


@when('the user lists the runs of "{flow:Name}" on "{environment:Name}"')
def step_list_runs(context, flow, environment):
    _server(context).runs(environment, flow)


@when('the user asks for the latest runs of "{environment:Name}" with that token')
def step_latest_runs_with_token(context, environment):
    _server(context).latest_runs(environment)


@when("the user retries the failed delivery")
def step_retry(context):
    _server(context).retry_failed_delivery()


@when("the user retries the failed delivery with that token")
def step_retry_with_token(context):
    _server(context).retry_failed_delivery()


@when("the user retries the failed delivery without a reason")
def step_retry_without_reason(context):
    _server(context).retry_failed_delivery()


@when('the user retries the failed delivery, giving the reason "{reason:Name}"')
def step_retry_with_reason(context, reason):
    _server(context).retry_failed_delivery(reason)


@when('the user skips that delivery from the command line, saying "{reason:Name}"')
def step_skip_delivery(context, reason):
    _server(context).skip_failed_delivery(reason)


@when('the developer checks the project against "{environment:Name}"')
def step_check_against(context, environment):
    _server(context).check(environment)


@when('a program asks for the status of "{environment:Name}" with that token')
def step_program_status(context, environment):
    _server(context).status(environment, as_json=True)


# -- Then ------------------------------------------------------------------


@then('the answer names the environment "{environment:Name}"')
def step_names_environment(context, environment):
    _ok(_server(context).names_environment(environment))


@then('the command fails, saying the token is not valid for "{environment:Name}"')
def step_token_not_valid(context, environment):
    assert _server(context).environment == environment, _server(context).environment
    _ok(_server(context).token_not_valid())


@then("it says to ask an administrator for a new token")
def step_ask_for_new_token(context):
    _ok(_server(context).says_ask_for_new_token())


@then('the audit log records the revocation of "{token:Name}"')
def step_audit_revocation(context, token):
    _ok(context.audit_log.token_revocation_problems(token))


@then("the command fails, saying the address must start with https")
def step_address_refused(context):
    _ok(_server(context).address_refused())


@then("the server receives nothing")
def step_server_receives_nothing(context):
    _ok(_server(context).nothing_sent())


@then('the answer shows "{flow:Name}" with its last run failed')
def step_shows_last_run_failed(context, flow):
    _ok(_server(context).shows_last_run(flow, sc.FAILED))


@then("the answer shows the failed run first, with its failed read task")
def step_failed_run_first(context):
    _ok(_server(context).failed_run_first("read"))


@then("the answer says the delivery is queued to run again")
def step_queued_again(context):
    _ok(_server(context).queued_again())


@then("the answer says the delivery is skipped")
def step_skipped(context):
    _ok(_server(context).skipped_it())


@then('the audit log records the skip under the token\'s user, saying "{reason:Name}"')
def step_skip_audited(context, reason):
    _ok(_server(context).skip_audited_problem(reason))


@then("the command fails, saying the token may only publish")
def step_only_publish(context):
    _ok(_server(context).refused_for_only_publishing())


@then("the command fails, saying retrying needs an operator")
def step_retry_needs_operator(context):
    _ok(_server(context).retry_refused_for_role())


@then('the command fails, saying "{environment:Name}" needs a reason for every change')
def step_needs_a_reason(context, environment):
    _ok(_server(context).refused_for_no_reason(environment))


@then('the audit log records the retry with the reason "{reason:Name}"')
def step_audit_retry(context, reason):
    _ok(context.audit_log.retry_problems(_server(context).failed_delivery, reason))


@then('the check fails, saying "{setting:Name}" has no value on "{environment:Name}"')
def step_check_fails_without_value(context, setting, environment):
    _ok(_server(context).check_fails_without_value(setting, environment))
