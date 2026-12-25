"""Steps of the package-install capability: the operator installing,
withdrawing and uninstalling the developer's published versions, the
environment's worker, and what the catalog and the audit log keep
(pages/package_installing.py).

Every quoted value is a Said: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when
from pages import package_installing as pi


@parse.with_pattern(r'[^"]+')
def _said(text):
    """A quoted value: any text without a quote (as steps/package_registry_steps.py has it; this file loads first)."""
    return text


register_type(Said=_said)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _installing(context):
    return context.package_installing


# -- Given -----------------------------------------------------------------


@given('the developer has published "{package:Said}", which declares the flow "{flow:Said}", to "{environment:Said}"')
def step_published_declaring(context, package, flow, environment):
    _installing(context).published(environment, package)


@given('the developer has published "{first:Said}" and "{second:Said}" to "{environment:Said}"')
def step_published_two(context, first, second, environment):
    _installing(context).published(environment, first, second)


@given('the developer has published "{package:Said}" to the protected environment "{environment:Said}"')
def step_published_protected(context, package, environment):
    _installing(context).published(environment, package, protected=True)


@given('the developer has published "{package:Said}", whose code fails when it is imported, to "{environment:Said}"')
def step_published_failing(context, package, environment):
    _installing(context).published_changed(environment, package, pi.FAILS_ON_IMPORT)


@given('the developer has built "{package:Said}", whose code fails when it is imported, carrying its libraries')
def step_built_failing(context, package):
    _installing(context).built_changed(package, pi.FAILS_ON_IMPORT, bundle=True)


@given(
    'the developer has published "{package:Said}", whose code ends its own process when it is imported, '
    'to "{environment:Said}"'
)
def step_published_crashing(context, package, environment):
    _installing(context).published_changed(environment, package, pi.ENDS_ITS_PROCESS)


@given('a worker is running for "{environment:Said}"')
def step_worker_running(context, environment):
    _installing(context).worker_running(environment)


@given('no worker is running for "{environment:Said}"')
def step_no_worker(context, environment):
    _installing(context).no_worker(environment)


@given('the operator has installed "{package:Said}" on "{environment:Said}"')
def step_installed(context, package, environment):
    _installing(context).published(environment, package)
    _installing(context).worker_running(environment)
    _installing(context).install(environment, package)
    _ok(_installing(context).installed(package))


@given('the operator has withdrawn "{package:Said}" on "{environment:Said}"')
def step_withdrawn(context, package, environment):
    _installing(context).withdraw(environment, package)
    _ok(_installing(context).says("withdrew %s %s" % tuple(package.rsplit(" ", 1))))


@given('a run of the flow "{flow:Said}" on "{package:Said}" has not finished')
def step_unfinished_run(context, flow, package):
    _installing(context).unfinished_run(flow, package)


# -- When ------------------------------------------------------------------


@when('the operator installs "{package:Said}" on "{environment:Said}" without naming a version')
def step_install_newest(context, package, environment):
    _installing(context).install_newest(environment, package)


@when('the operator installs "{package:Said}" on "{environment:Said}"')
def step_install(context, package, environment):
    _installing(context).install(environment, package)


@when('the operator withdraws "{package:Said}" on "{environment:Said}", giving no reason')
def step_withdraw_without_reason(context, package, environment):
    _installing(context).withdraw(environment, package)


@when('the operator uninstalls "{package:Said}" on "{environment:Said}"')
def step_uninstall(context, package, environment):
    _installing(context).uninstall(environment, package)


@when('the developer publishes "{package:Said}" to "{environment:Said}" and asks to install it, with that token')
def step_publish_and_install_with_token(context, package, environment):
    _installing(context).publish_and_install(environment, package)


@when('the operator publishes "{package:Said}" to "{environment:Said}" and asks to install it')
def step_publish_and_install(context, package, environment):
    _installing(context).publish_and_install(environment, package)


# -- Then ------------------------------------------------------------------


@then('the answer says "{package:Said}" is installed')
def step_says_installed(context, package):
    _ok(_installing(context).installed(package))


@then('the answer says "{package:Said}" is already installed')
def step_says_already_installed(context, package):
    _ok(_installing(context).says(pi.ALREADY_INSTALLED % tuple(package.rsplit(" ", 1))))


@then('the answer says "{package:Said}" is waiting for a worker')
def step_says_waiting(context, package):
    _ok(_installing(context).says(pi.WAITING % tuple(package.rsplit(" ", 1))))


@then('the answer says it chose "{package:Said}", with its checksum and who published it')
def step_says_chose_with_checksum(context, package):
    _ok(_installing(context).chose(package))


@then('the answer says it chose "{package:Said}"')
def step_says_chose(context, package):
    _ok(_installing(context).chose(package))


@then('the audit log records the install of "{package:Said}" with its checksum')
def step_install_audited(context, package):
    _ok(_installing(context).audited_install(package))


@then('the catalog of "{environment:Said}" lists the flow "{flow:Said}", switched off')
def step_lists_flow_off(context, environment, flow):
    _ok(_installing(context).lists_flow_off(flow))


@then('the catalog of "{environment:Said}" still lists the flow "{flow:Said}"')
def step_still_lists_flow(context, environment, flow):
    _ok(_installing(context).lists_flow_off(flow))


@then('the catalog of "{environment:Said}" does not list "{package:Said}"')
def step_does_not_list(context, environment, package):
    _ok(_installing(context).lacks(package))


@then("the install is refused by the load check, saying what the code's error was")
def step_refused_code_error(context):
    _ok(_installing(context).refused(pi.LOAD_REFUSED, pi.ERROR_SAID))


@then("the install is refused by the load check, saying its process crashed three times")
def step_refused_crashed(context):
    _ok(_installing(context).refused(pi.LOAD_REFUSED, pi.CRASHED_THREE_TIMES))


@then('the install is refused, saying "{package:Said}" is withdrawn and to publish a new version')
def step_refused_withdrawn(context, package):
    _ok(_installing(context).refused(pi.WITHDRAWN % tuple(package.rsplit(" ", 1)), pi.PUBLISH_A_NEW_VERSION))


@then('the withdrawal is refused, saying "{environment:Said}" needs a reason for every change')
def step_withdrawal_needs_reason(context, environment):
    _ok(_installing(context).refused(pi.NEEDS_A_REASON % environment))


@then('the answer says "{package:Said}" is uninstalled')
def step_says_uninstalled(context, package):
    _ok(_installing(context).says(pi.UNINSTALLED % tuple(package.rsplit(" ", 1))))


@then('the operator can install "{package:Said}" on "{environment:Said}" again')
def step_can_install_again(context, package, environment):
    _installing(context).install(environment, package)
    _ok(_installing(context).installed(package))


@then('the command fails, saying unfinished work uses "{package:Said}" and to wait for it or cancel it')
def step_refused_in_use(context, package):
    _ok(_installing(context).refused(pi.IN_USE % tuple(package.rsplit(" ", 1)), pi.WAIT_OR_CANCEL))


@then("the answer says installing it needs an operator")
def step_says_needs_operator(context):
    _ok(_installing(context).says(pi.NEEDS_AN_OPERATOR))


@then('the answer says "{package:Said}" is published and installed')
def step_says_published_and_installed(context, package):
    _ok(_installing(context).says("published %s %s" % tuple(package.rsplit(" ", 1))))
    _ok(_installing(context).installed(package))
