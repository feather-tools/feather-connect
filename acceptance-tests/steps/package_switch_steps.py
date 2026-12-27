"""Steps of the package-switch capability: the operator switching a package between its installed
versions, what the environment then serves, and the checks before a switch (pages/package_switching.py).

Every quoted value is a Said (registered by steps/package_install_steps.py): text with no quote in
it, so a step's line never matches a longer step that starts the same way."""

from behave import given, then, when
from pages import package_publishing as pp
from pages import package_switching as ps


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _switching(context):
    return context.package_switching


def _version_of(package_version):
    return pp.split(package_version)[1]


# -- Given -----------------------------------------------------------------


@given('the operator has installed "{first:Said}" and "{second:Said}" on "{environment:Said}"')
def step_installed_two(context, first, second, environment):
    for package_version in (first, second):
        _switching(context).installed(environment, package_version)


@given('the operator has installed "{package:Said}" on the protected environment "{environment:Said}"')
def step_installed_protected(context, package, environment):
    context.package_publishing.environment(environment, protected=True)
    _switching(context).installed(environment, package)


@given('"{package:Said}" is switched on on "{environment:Said}"')
def step_switched_on(context, package, environment):
    _switching(context).switched_on(environment, package)


@given('"{package:Said}" is switched on on "{environment:Said}", with its flow "{flow:Said}" on')
def step_switched_on_flow_on(context, package, environment, flow):
    _switching(context).with_flow(package, flow)
    _switching(context).switched_on(environment, package)
    _ok(None if _switching(context).set_flow(flow, "on").ended_well() else _switching(context).answer)


@given('"{package:Said}" is switched on on "{environment:Said}", with its flow "{flow:Said}" off')
def step_switched_on_flow_off(context, package, environment, flow):
    _switching(context).with_flow(package, flow)
    _switching(context).switched_on(environment, package)


@given(
    '"{package:Said}" is switched on on "{environment:Said}", with its flow "{flow:Said}" waiting for the data of '
    '"{waited:Said}"'
)
def step_recorded_waiting(context, package, environment, flow, waited):
    _switching(context).recorded_waiting(environment, package, flow, waited)


@given(
    '"{package:Said}" is switched on on "{environment:Said}", with its flow "{flow:Said}" on and waiting for the '
    'data of "{waited:Said}"'
)
def step_recorded_waiting_on(context, package, environment, flow, waited):
    _switching(context).recorded_waiting(environment, package, flow, waited)
    _ok(None if _switching(context).set_flow(flow, "on").ended_well() else _switching(context).answer)


@given('the operator has installed "{package:Said}", which adds the flow "{flow:Said}", on "{environment:Said}"')
def step_installed_adding(context, package, flow, environment):
    _switching(context).with_flow(package, flow)
    _switching(context).installed(environment, package)


@given(
    'the operator has installed "{package:Said}", which no longer has the flow "{flow:Said}", on "{environment:Said}"'
)
def step_installed_dropping(context, package, flow, environment):
    _switching(context).without_flow(package, flow)
    _switching(context).installed(environment, package)


@given(
    'the operator has installed "{package:Said}", whose connection "{connection:Said}" needs the secret '
    '"{secret:Said}", on "{environment:Said}"'
)
def step_installed_needing_secret(context, package, connection, secret, environment):
    _switching(context).with_secret(package, connection, secret)
    _switching(context).installed(environment, package)


@given(
    'the operator has installed "{package:Said}", whose connection "{connection:Said}" can do without the secret '
    '"{secret:Said}", on "{environment:Said}"'
)
def step_installed_without_needing_secret(context, package, connection, secret, environment):
    _switching(context).with_secret(package, connection, secret, needed=False)
    _switching(context).installed(environment, package)


@given('the connection "{connection:Said}" has no value for "{secret:Said}" on "{environment:Said}"')
def step_no_secret(context, connection, secret, environment):
    """Nothing to do: no scenario's step sets one."""


@given('a run of the flow "{flow:Said}" on "{package:Said}" is queued')
def step_run_queued(context, flow, package):
    _switching(context).queued_run(flow, package, later=True)


@given('a delivery of the flow "{flow:Said}" on "{package:Said}" is waiting to be sent')
def step_delivery_waiting(context, flow, package):
    _switching(context).waiting_delivery(flow)


@given(
    'the operator has installed "{package:Said}", whose flow "{taker:Said}" takes over the route of "{flow:Said}", '
    'on "{environment:Said}"'
)
def step_installed_taking_over(context, package, taker, flow, environment):
    _switching(context).with_flow_taken_over(package, flow, taker)
    _switching(context).installed(environment, package)


@given('"{first:Said}" served on "{environment:Said}", and "{second:Said}" is switched on now')
def step_served_before(context, first, environment, second):
    _switching(context).switched_on(environment, first)
    _switching(context).switched_on(environment, second)


@given('"{package:Said}" is switched on on "{environment:Said}", and "{other:Said}" never served there')
def step_never_served(context, package, environment, other):
    _switching(context).switched_on(environment, package)


@given(
    'the switch of "{package:Said}" to "{version:Said}" on "{environment:Said}" failed to start ten times, '
    'the last time with "{error:Said}"'
)
def step_failed_ten_times(context, package, version, environment, error):
    _switching(context).installed(environment, "%s %s" % (package, version))
    _switching(context).failed_ten_times(environment, package, version, error)


@given('a deliver task of "{package:Said}" failed on "{environment:Said}"')
def step_failed_delivery(context, package, environment):
    _switching(context).switched_on(environment, package)
    _switching(context).failed_delivery("%s.%s" % (pp.split(package)[0], pp.FLOW), package)


@given('"{package:Said}" is switched on on "{environment:Said}", and "{other:Said}" was uninstalled')
def step_on_other_uninstalled(context, package, environment, other):
    _switching(context).switched_on(environment, package)
    _switching(context).uninstall(environment, other)


# -- When ------------------------------------------------------------------


@when('the operator switches "{package:Said}" to "{version:Said}" on "{environment:Said}"')
def step_switch(context, package, version, environment):
    _switching(context).switch(environment, package, version)


@when('the operator switches "{package:Said}" to "{version:Said}" on "{environment:Said}", giving no reason')
def step_switch_without_reason(context, package, version, environment):
    _switching(context).switch(environment, package, version)


@when('the operator switches the flow "{flow:Said}" on, on "{environment:Said}"')
def step_switch_flow_on(context, flow, environment):
    _switching(context).set_flow(flow, "on")


@when('the operator lists the packages of "{environment:Said}"')
def step_list_packages(context, environment):
    _switching(context).packages(environment)


@when('the operator starts the switch of "{package:Said}" on "{environment:Said}" again')
def step_restart(context, package, environment):
    _switching(context).restart(environment, package)


@when('the operator retries the task on "{environment:Said}"')
def step_retry(context, environment):
    _switching(context).retry(environment)


@when('the operator retries the task on "{environment:Said}" on the switched-on version')
def step_retry_on_switched_on(context, environment):
    _switching(context).retry(environment, on_switched_on=True)


@when('the operator withdraws "{package:Said}" on "{environment:Said}"')
def step_withdraw(context, package, environment):
    context.package_installing.withdraw(environment, package)


# -- Then ------------------------------------------------------------------


@then('the packages of "{environment:Said}" show "{package:Said}" switched on, with its checksum')
def step_shows_on(context, environment, package):
    _ok(_switching(context).shows(environment, package, waited=True))


@then('the packages of "{environment:Said}" show "{package:Said}" switched on, switching to "{version:Said}"')
def step_shows_switching(context, environment, package, version):
    _ok(_switching(context).shows(environment, package, target=version))


@then(
    'the packages of "{environment:Said}" show "{package:Said}" switched on, the switch to "{version:Said}" failed '
    'with "{error:Said}"'
)
def step_shows_failed(context, environment, package, version, error):
    _ok(_switching(context).shows(environment, package, target=version, failed_with=error))


@then('the packages of "{environment:Said}" show "{package:Said}" switched on, running a withdrawn version')
def step_shows_withdrawn(context, environment, package):
    _ok(_switching(context).shows(environment, package, withdrawn=True))


@then('the audit log records the switch of "{package:Said}" from "{before:Said}" to "{after:Said}" by the operator')
def step_switch_audited(context, package, before, after):
    _ok(_switching(context).audited_switch(package, before, after))


@then('the unfinished run of "{flow:Said}" is still on "{package:Said}"')
def step_run_still_on(context, flow, package):
    _ok(_switching(context).run_on(flow, package))


@then('the next run of "{flow:Said}" starts on "{package:Said}"')
def step_next_run_on(context, flow, package):
    _ok(_switching(context).eventually(_switching(context).next_run_on, flow, package))


@then('the catalog of "{environment:Said}" lists the flow "{flow:Said}" of "{package:Said}", switched on')
def step_lists_flow_on(context, environment, flow, package):
    _ok(_switching(context).eventually(_switching(context).flow_held, flow, package, switch="on"))


@then('the catalog of "{environment:Said}" lists the flow "{flow:Said}" of "{package:Said}", switched off')
def step_lists_flow_off_at(context, environment, flow, package):
    _ok(_switching(context).eventually(_switching(context).flow_held, flow, package, switch="off"))


@then('the catalog of "{environment:Said}" no longer lists the flow "{flow:Said}"')
def step_no_longer_lists(context, environment, flow):
    _ok(_switching(context).eventually(_switching(context).flow_held, flow, in_code=False))


@then('the queued run of "{flow:Said}" is cancelled')
def step_run_cancelled(context, flow):
    _ok(_switching(context).eventually(_switching(context).run_cancelled, flow))


@then('the waiting delivery is sent once, by "{package:Said}"')
def step_delivery_sent(context, package):
    _ok(_switching(context).eventually(_switching(context).delivery_sent_by, package))


@then("the waiting delivery is skipped, saying its route is no longer in the code")
def step_delivery_skipped(context):
    _ok(_switching(context).eventually(_switching(context).delivery_skipped))


@then('the switch is refused, saying "{package:Said}" is not installed and to install it first')
def step_refused_not_installed(context, package):
    _ok(_switching(context).refused(ps.NOT_INSTALLED % pp.split(package), ps.INSTALL_IT_FIRST))


@then('the switch is refused, naming the connection "{connection:Said}" and its secret "{secret:Said}"')
def step_refused_secret(context, connection, secret):
    _ok(_switching(context).refused(ps.SECRET_WITHOUT_VALUE % (connection, secret)))


@then('the change is refused, naming "{flow:Said}", which is off')
def step_change_refused(context, flow):
    _ok(_switching(context).refused(ps.WAITS_FOR % flow, ps.WHICH_IS_OFF))


@then('the switch is refused, naming "{waiting:Said}" and "{producer:Said}"')
def step_refused_naming_both(context, waiting, producer):
    _ok(_switching(context).refused(waiting, ps.WAITS_FOR % producer))


@then('the switch is refused, saying "{package:Said}" has never served on "{environment:Said}"')
def step_refused_never_served(context, package, environment):
    _ok(_switching(context).refused(ps.NEVER_SERVED % pp.split(package), ps.HAS_NEVER_SERVED))


@then('the retry is refused, saying "{package:Said}" is no longer installed')
def step_retry_refused(context, package):
    _ok(_switching(context).refused(ps.NO_LONGER_INSTALLED % pp.split(package)))


@then('the task is queued again on "{package:Said}"')
def step_task_queued_on(context, package):
    _ok(_switching(context).says(ps.QUEUED_ON_SWITCHED_ON))
    _ok(_switching(context).task_on(package))


@then('the switch is refused, saying "{environment:Said}" needs a reason for every change')
def step_switch_needs_reason(context, environment):
    _ok(_switching(context).refused(ps.NEEDS_A_REASON % environment))


# -- newest-version-wins: a switch never takes fetch away from pushed data ------------------------------------


@given('"{package:Said}" is switched on on "{environment:Said}", whose orders the shop pushes as events and can fetch '
       "one by one")  # fmt: skip
def step_on_fetching(context, package, environment):
    _switching(context).with_pushed_orders(package, fetches=True)
    _switching(context).switched_on(environment, package)


@given('the operator has installed "{package:Said}", whose orders the shop can\'t fetch one by one, on '
       '"{environment:Said}"')  # fmt: skip
def step_installed_not_fetching(context, package, environment):
    _switching(context).with_pushed_orders(package, fetches=False)
    _switching(context).installed(environment, package)


@given('"{package:Said}" was switched on on "{environment:Said}", whose orders the shop pushes as events but can\'t '
       "fetch one by one")  # fmt: skip
def step_was_on_not_fetching(context, package, environment):
    _switching(context).with_pushed_orders(package, fetches=False)
    _switching(context).switched_on(environment, package)


@given('"{package:Said}" is switched on on "{environment:Said}" since, whose orders the shop can fetch one by one')
def step_on_since_fetching(context, package, environment):
    _switching(context).with_pushed_orders(package, fetches=True)
    _switching(context).switched_on(environment, package)


@when('the operator switches "{package:Said}" back to "{version:Said}" on "{environment:Said}"')
def step_switch_back(context, package, version, environment):
    _switching(context).switch(environment, package, version)


@then("the switch is refused, saying the orders' source must keep its fetch by key, or the data go to a new dataset")
def step_refused_keep_fetch(context):
    _ok(_switching(context).refused(ps.KEEP_FETCH, ps.NEW_DATASET))


@then("the switch is refused, saying to switch the flow off and publish a fix that keeps the orders' fetch by key")
def step_refused_switch_off(context):
    _ok(_switching(context).refused(ps.SWITCH_THE_FLOW_OFF, ps.PUBLISH_A_FIX, ps.KEEP_FETCH))


@then('"{package:Said}" is still switched on on "{environment:Said}"')
def step_still_on(context, package, environment):
    name, version = pp.split(package)
    _ok(_switching(context).shows_no_switch(environment, name, live=version))
