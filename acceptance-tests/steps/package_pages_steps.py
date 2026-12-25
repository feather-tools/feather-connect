"""Steps of the dashboard's Packages pages (package-install, package-switch): the packages, a package's
page, its installs, and its switches confirmed, tried again and cancelled (pages/package_pages.py), on the
dashboard of the environment the scenario's commands talk to (pages/package_publishing.py).

The versions published and installed, the environment's worker, `fcon packages` and the switches made by
command are the steps of package_registry_steps.py, package_install_steps.py and package_switch_steps.py.
"the viewer is refused the page" is said of the Flows page too (flow_pages_steps.py): it checks the page
the viewer opened last (`context.opened`).

Every quoted value is a Said (registered by steps/package_install_steps.py): text with no quote in it."""

from behave import given, then, when

from pages import package_pages as ppg
from pages import package_publishing as pp
from pages.connection_pages import OPERATOR


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _page(context):
    """The page of a package, or the confirmation of its switch."""
    return context.package_page


def _switching(context):
    return context.package_switching


def _environment(context):
    """The name of the environment the scenario started, whose dashboard is open."""
    return context.server_commands.environment


# -- the dashboard of an environment ---------------------------------------------------------


@given('an operator is signed in to the dashboard of "{environment:Said}"')
def step_operator_signed_in_to(context, environment):
    context.package_publishing.environment(environment)
    context.dashboard.sign_in_operator()


@given('a viewer is signed in to the dashboard of "{environment:Said}"')
def step_viewer_signed_in_to(context, environment):
    context.package_publishing.environment(environment)
    context.dashboard.sign_in_viewer()


# -- the versions and switches a scenario starts from -------------------------------------------


@given('"{package:Said}" also has the flow "{flow:Said}"')
def step_also_has_flow(context, package, flow):
    """The version switched on was built from the project's first flow and the flow the words added to it."""
    _ok(_switching(context).flow_held(flow, package))


@given(
    'the operator has installed "{package:Said}", which adds the flow "{added:Said}" and no longer has the flow '
    '"{dropped:Said}", on "{environment:Said}"'
)
def step_installed_adding_and_dropping(context, package, added, dropped, environment):
    _switching(context).with_flow(package, added)
    _switching(context).without_flow(package, dropped)
    _switching(context).installed(environment, package)


@given(
    'the operator has switched "{package:Said}" to "{version:Said}" on "{environment:Said}", which has failed to '
    "start {times:d} times"
)
def step_switched_failing(context, package, version, environment, times):
    _switching(context).failed_to_start(environment, package, version, times)
    _ok(_switching(context).is_switching(environment, package, version, failed_starts=times))


@given('another operator has switched "{package:Said}" to "{version:Said}" on "{environment:Said}"')
def step_another_has_switched(context, package, version, environment):
    """By command: its token belongs to an operator of its own, not to the one signed in."""
    _switching(context).switch(environment, package, version)
    _ok(_switching(context).says())
    _ok(_switching(context).is_switching(environment, package, version))


@given('the operator has the confirmation of the switch of "{package:Said}" to "{version:Said}" open')
def step_has_confirmation_open(context, package, version):
    _page(context).ask_to_switch(package, version)


# -- what the person does ------------------------------------------------------------------------


@when("the viewer opens the Packages page")
@when("the operator opens the Packages page")
def step_open_packages(context):
    context.opened = context.packages_page
    context.packages_page.open()


@when('the operator opens the page of the package "{package:Said}"')
def step_open_package(context, package):
    _page(context).open(package)


@when('the operator installs "{version:Said}" from the page of the package "{package:Said}"')
def step_install_from_page(context, version, package):
    _page(context).install(package, version)


@when('the operator double-clicks to install "{version:Said}" on the page of the package "{package:Said}"')
def step_double_click_install(context, version, package):
    _page(context).double_click_install(package, version)


@when('the operator asks to switch to "{version:Said}" on the page of the package "{package:Said}"')
def step_ask_to_switch(context, version, package):
    _page(context).ask_to_switch(package, version)


@when("the operator confirms the switch")
def step_confirm(context):
    _page(context).confirm()


@when('the operator confirms the switch of "{package:Said}" to "{version:Said}", giving no reason')
def step_confirm_without_reason(context, package, version):
    _page(context).ask_to_switch(package, version)
    _page(context).confirm()


@when('the operator tries the switch again on the page of the package "{package:Said}"')
def step_try_again(context, package):
    _page(context).try_again(package)


@when('the operator cancels the switch on the page of the package "{package:Said}"')
def step_cancel_switch(context, package):
    _page(context).cancel_switch(package)


# -- publishing a package file (package-registry) ---------------------------------------------------


@when("the operator publishes the file on the packages page")
def step_publish_file(context):
    """The file the developer built last, handed over."""
    context.packages_page.publish(context.package_publishing.file)


@when("the operator publishes the file on the packages page, asking to install it now")
def step_publish_file_and_install(context):
    context.packages_page.publish(context.package_publishing.file, install=True)


@when("the operator publishes a file that is no package on the packages page")
def step_publish_no_package(context):
    context.packages_page.publish_no_package()


@when("the viewer sends a package file to the packages page")
def step_viewer_sends_file(context):
    """A file the operator could have published: only the viewer's role stands in its way."""
    file = context.package_publishing.build(pp.PACKAGE)
    context.viewer_not_refused = context.packages_page.publish_refused_problem(file)


@then("the viewer is refused")
def step_viewer_publish_refused(context):
    _ok(context.viewer_not_refused)


@then('the page of "{package:Said}" says "{version:Said}" is published, and offers to install it')
def step_says_published(context, package, version):
    _ok(_page(context).published_problem(package, version))


@then('the page of "{package:Said}" says "{version:Said}" was already published')
def step_says_published_already(context, package, version):
    _ok(_page(context).published_already_problem(package, version))


@then("the packages page says the file is not a package file, and to build it again")
def step_says_no_package(context):
    _ok(context.packages_page.no_package_problem())


@then('the page of "{package:Said}" says why "{version:Said}" was not installed, and offers to install it again')
def step_says_not_installed(context, package, version):
    _ok(_page(context).not_installed_problem(package, version))


# -- who may see the pages ------------------------------------------------------------------------


@then("the viewer is refused the page")
def step_viewer_refused(context):
    _ok(context.opened.refused_problem())


@then('a switch of "{package:Said}" the viewer sends is refused')
def step_viewer_switch_refused(context, package):
    """A switch to the version switched on, the scenario's only one: still on, with no switch, afterwards."""
    live = _switching(context).packages(_environment(context))[package]["live"]
    _ok(context.packages_page.switch_refused_problem(package, live))
    _ok(_switching(context).shows_no_switch(_environment(context), package, live))


# -- what the list shows ----------------------------------------------------------------------------


@then('it lists "{package:Said}" with none switched on')
def step_lists_none_on(context, package):
    _ok(context.packages_page.lists_problem(package, ppg.NONE_ON))


@then('it lists "{package:Said}" with "{version:Said}" switched on, "{state:Said}", with "{error:Said}"')
def step_lists_with_error(context, package, version, state, error):
    _ok(context.packages_page.lists_problem(package, version, state, error))


@then('it lists "{package:Said}" with "{version:Said}" switched on, "{state:Said}"')
def step_lists_with_state(context, package, version, state):
    _ok(context.packages_page.lists_problem(package, version, state))


@then('the state of "{package:Said}" reads the same in the command line\'s list')
def step_same_in_command(context, package):
    said = _switching(context).state_in_words(_environment(context), package)
    _ok(context.packages_page.same_words_problem(package, said))


# -- what a package's page shows ----------------------------------------------------------------------


@then('it shows "{newer:Said}" as published, then "{older:Said}" as installed and switched on')
def step_shows_versions(context, newer, older):
    _ok(_page(context).versions_problem((newer, (ppg.PUBLISHED,)), (older, (ppg.INSTALLED, ppg.IS_ON))))


@then('the page then shows "{package:Said}" as installed, without the operator doing anything more')
def step_comes_to_show_installed(context, package):
    _ok(_page(context).comes_to_show_installed_problem(pp.split(package)[1]))


@then('the page shows "{package:Said}" as installing, waiting for a worker')
def step_shows_installing(context, package):
    _ok(_page(context).waits_for_worker_problem(pp.split(package)[1]))


@then('the page then shows "{package:Said}" as refused, with the code\'s error and what to do')
def step_comes_to_show_refused(context, package):
    _ok(_page(context).comes_to_show_refused_problem(pp.split(package)[1]))


@then('one install of "{package:Said}" is queued')
def step_one_install(context, package):
    _ok(_page(context).waits_for_worker_problem(pp.split(package)[1]))  # both presses have been answered
    states = _page(context).installs(*pp.split(package))
    assert states == ["queued"], "the installs asked for of %s are %r, not one, queued" % (package, states)


@then('the page of the package shows "{version:Said}" switched on, "{switch:Said}"')
def step_shows_switch(context, version, switch):
    _ok(_page(context).shows_problem(version, switch))


@then('the page of the package shows "{version:Said}" switched on and no switch')
def step_shows_no_switch(context, version):
    _ok(_page(context).shows_problem(version))


# -- the confirmation, and the refusals -----------------------------------------------------------------


@then('the confirmation names "{version:Said}", with "{added:Said}" added, "{dropped:Said}" dropped and '
      '"{kept:Said}" kept')  # fmt: skip
def step_confirmation_names(context, version, added, dropped, kept):
    _ok(_page(context).confirmation_problem(version, {added: ppg.ADDED, dropped: ppg.DROPPED, kept: ppg.KEPT}))


@then('the operator is told the connection "{connection:Said}" has no value for its secret "{secret:Said}"')
def step_told_no_value(context, connection, secret):
    _ok(_page(context).told_no_value_problem(connection, secret))


@then('the operator can go on to the connection "{connection:Said}" from there')
def step_go_on_to_connection(context, connection):
    _ok(_page(context).leads_to_connection_problem(connection))


@then("the operator can't confirm the switch")
def step_cannot_confirm(context):
    _ok(_page(context).cannot_confirm_problem())


@then('the page says "{environment:Said}" needs a reason for every change')
def step_page_needs_reason(context, environment):
    _ok(_page(context).refused_for_no_reason(environment))


@then("the page says someone else changed the package since it was read")
def step_page_changed(context):
    _ok(_page(context).refused_as_changed_since_read())


# -- what the environment holds -----------------------------------------------------------------------------


@then('the packages of "{environment:Said}" show "{package:Said}" switched on, and no switch')
def step_packages_show_no_switch_on(context, environment, package):
    _ok(_switching(context).shows_no_switch(environment, *pp.split(package)))


@then('the packages of "{environment:Said}" show no switch of "{package:Said}"')
def step_packages_show_no_switch(context, environment, package):
    _ok(_switching(context).shows_no_switch(environment, package))


@then('the switch of "{package:Said}" to "{version:Said}" on "{environment:Said}" still counts {times:d} failed starts')
def step_still_counts(context, package, version, environment, times):
    _ok(_switching(context).is_switching(environment, package, version, failed_starts=times))


@then('the audit log records the install of "{package:Said}" by the operator')
def step_audit_install(context, package):
    _ok(context.audit_log.install_problems(pp.split(package)[1], OPERATOR[0]))


@then("the audit log records both, by the operator")
def step_audit_both(context):
    """The switch tried again, then cancelled."""
    _ok(context.audit_log.switch_problems(("switching", "none"), OPERATOR[0]))
