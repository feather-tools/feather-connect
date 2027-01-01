"""Steps of the dev-loop capability: a flow tried on a hub of the developer's own (pages/dev_loop.py)."""

from behave import given, then, when

from pages import dev_loop as dl
from pages import project_commands as pc


def _loop(context):
    """The scenario's hub and tries."""
    return context.dev_loop


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- Given -----------------------------------------------------------------


@given("a hub of the developer's own is running, with a worker")
def step_hub(context):
    _loop(context).hub_running()


@given('the developer has tried the flow "{flow}" of the project "{folder}" on their hub')
def step_tried(context, flow, folder):
    _loop(context).tried(flow, folder)


@given('the developer has tried the flow "{flow}" of the project "{folder}" on their hub, each record saying when it '
       "was read, which the dataset leaves out of what makes a change")  # fmt: skip
def step_tried_with_read_times(context, flow, folder):
    _loop(context).tried_with_read_times(flow, folder)


@given('the project\'s ".env" file gives the hub\'s address and token')
def step_hub_in_file(context):
    _loop(context).hub_in_project_file()


@given('the environment "{environment}" is a server on another machine')
def step_another_machine(context, environment):
    _loop(context).another_machine(environment)


@given('a protected server "{environment}" is running on the developer\'s machine')
def step_protected(context, environment):
    _loop(context).protected_server(environment)


# -- When ------------------------------------------------------------------


@when('the developer tries the flow "{flow}" on their hub')
def step_try(context, flow):
    _loop(context).try_flow(flow)


@when('the developer tries the flow "{flow}", with nothing about the hub in the environment')
def step_try_from_file(context, flow):
    assert not {pc.HUB_ADDRESS, pc.HUB_TOKEN} & _loop(context).server.settings.keys()
    _loop(context).try_flow(flow)


@when('the developer adds a fourth order and tries the flow "{flow}" again')
def step_try_again(context, flow):
    _loop(context).add_fourth_order()
    _loop(context).try_flow(flow)


@when('the developer changes only when each record was read and tries the flow "{flow}" again')
def step_read_again_later(context, flow):
    _loop(context).read_again_later()
    _loop(context).try_flow(flow)


@when('the developer tries the flow "{flow}" on "{environment}"')
def step_try_on(context, flow, environment):
    _loop(context).try_flow(flow, environment)


# -- Then ------------------------------------------------------------------


@then("the answer says the run read {read:d} records, all {new:d} new, and its destination received all {received:d}")
def step_all_new(context, read, new, received):
    _ok(_loop(context).read_and_received(read, new, 0, received))


@then("the answer says the run read {read:d} records, {new:d} new and {unchanged:d} unchanged, and its destination "
      "received {received:d}")  # fmt: skip
def step_some_new(context, read, new, unchanged, received):
    _ok(_loop(context).read_and_received(read, new, unchanged, received))


@then('the project\'s version is still "{version}"')
def step_version(context, version):
    found = _loop(context).project_version()
    assert found == version, found


@then('the answer shows record {record:d} set aside, because "{reason}"')
def step_set_aside(context, record, reason):
    _ok(_loop(context).set_aside(record, reason))


@then("the command fails, saying a flow is tried only on a server on this machine")
def step_only_this_machine(context):
    _ok(_loop(context).refused(dl.ONLY_THIS_MACHINE))


@then('nothing was sent to "{environment}"')
def step_nothing_sent(context, environment):
    _ok(_loop(context).nothing_sent())


@then('the command fails, saying "{environment}" is protected')
def step_is_protected(context, environment):
    _ok(_loop(context).refused(dl.IS_PROTECTED % environment))


@then('no version of "{package}" was published to "{environment}"')
def step_not_published(context, package, environment):
    _ok(_loop(context).not_published(package))
