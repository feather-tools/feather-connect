"""Steps of the connections capability on the dashboard: the Connections list and a connection's
page (pages/connection_pages.py), on the scenario's own product, where the package "shop-flows" is
recorded and `fcon connections` runs (pages/connection_commands.py).

The package's recording, the operator's values set by command as setup, the command's view of a
connection and the audit log's records are the steps of connections_steps.py and
catalog_and_settings_steps.py. CText and CSetting mean what they mean there (a quoted value without
a quote; a setting as the words name it, "base address"); behave loads this file first, so they are
registered here as well, the same.
"""

import parse
from behave import given, register_type, then, when

from pages import connection_pages as cpages
from pages import connection_project as cp


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"base address|client id|batch size")
def _setting(text):
    """A connection's setting as the words name it."""
    return text


register_type(CText=_text, CSetting=_setting)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- who is signed in --------------------------------------------------------------------


@given("a viewer is signed in to the dashboard")
def step_viewer_signed_in(context):
    context.dashboard.sign_in_viewer()


@given("an operator is signed in to the dashboard")
def step_operator_signed_in(context):
    context.dashboard.sign_in_operator()


@given("an operator is signed in to the dashboard, the server slow to answer")
def step_operator_signed_in_slow(context):
    context.dashboard.sign_in_operator()
    context.connection_page.server_slow()
    context.run_actions.server_slow()
    context.flows_page.server_slow()
    context.route_page.server_slow()


@given('two operators have the page of the connection "{name:CText}" open')
def step_two_operators_open(context, name):
    context.connection_project.ensure_recorded()
    context.dashboard.sign_in_two_operators()
    for who in (cpages.FIRST_OPERATOR, cpages.SECOND_OPERATOR):
        context.connection_page.as_person(who)
        context.connection_page.start_edit(name, "base address")  # the form reads the version in force


@given('the first saves the {setting:CSetting} "{value:CText}", giving the reason "{reason:CText}"')
def step_first_saves(context, setting, value, reason):
    context.connection_page.as_person(cpages.FIRST_OPERATOR)
    context.connection_page.save_edit(setting, value, reason)
    _ok(context.connection_page.shows_operator_problem(setting, value))


# -- a worker for the connection's test ---------------------------------------------------


def _is_the_package(package_version):
    assert package_version == "%s %s" % (cp.PACKAGE, cp.VERSION), "the suite's package is %s %s" % (cp.PACKAGE,
                                                                                                cp.VERSION)


@given('the operator has set the secret "{secret:CText}" of "{name:CText}" to the ERP\'s key')
def step_has_set_erp_key(context, secret, name):
    context.connection_project.ensure_recorded()
    context.connections.ready_to_connect(name)
    context.connections.has_set_secret(name, secret, cp.ACCEPTED_KEY)


@given('a worker hosts "{package_version:CText}"')
def step_worker_hosts(context, package_version):
    _is_the_package(package_version)
    context.connections.worker_hosting()


@given('no worker hosts "{package_version:CText}"')
def step_no_worker_hosts(context, package_version):
    _is_the_package(package_version)
    _ok(context.connections.no_worker_hosting())


# -- what the person does -------------------------------------------------------------------


@when("the viewer opens the Connections page")
@when("the operator opens the Connections page")
def step_open_list(context):
    context.connections_list.open()


@when('the operator opens the page of the connection "{name:CText}"')
def step_open_connection(context, name):
    context.connection_page.open(name)


@when('the operator edits the {setting:CSetting} of "{name:CText}" on its page to "{value:CText}", giving the '
      'reason "{reason:CText}"')  # fmt: skip
def step_edit_on_page(context, setting, name, value, reason):
    context.connection_page.edit(name, setting, value, reason)


@when('the operator edits the {setting:CSetting} of "{name:CText}" on its page to "{value:CText}", giving no reason')
def step_edit_on_page_no_reason(context, setting, name, value):
    context.connection_page.edit(name, setting, value, None)


@when('the operator clears the {setting:CSetting} of "{name:CText}" on its page, giving the reason "{reason:CText}"')
def step_clear_on_page(context, setting, name, reason):
    context.connection_page.clear(name, setting, reason)


@when('the operator sets the secret "{secret:CText}" of "{name:CText}" on its page to "{value:CText}", giving the '
      'reason "{reason:CText}"')  # fmt: skip
def step_set_secret_on_page(context, secret, name, value, reason):
    context.connection_page.set_secret(name, secret, value, reason)


@when('the second saves the {setting:CSetting} "{value:CText}", giving the reason "{reason:CText}"')
def step_second_saves(context, setting, value, reason):
    context.connection_page.as_person(cpages.SECOND_OPERATOR)
    context.connection_page.save_edit(setting, value, reason)


@when('the operator double-clicks Save on an edit of the {setting:CSetting} of "{name:CText}", giving the reason '
      '"{reason:CText}"')  # fmt: skip
def step_double_click_save(context, setting, name, reason):
    context.connection_page.double_click_save(name, setting, reason)


@when('the operator presses Test connection on the page of "{name:CText}"')
def step_press_test(context, name):
    context.tested = name
    context.connection_page.press_test(name)


@when('the operator double-clicks Test connection on the page of "{name:CText}"')
def step_double_click_test(context, name):
    context.tested = name
    context.connection_page.double_click_test(name)


# -- what the page shows -----------------------------------------------------------------------


@then("the page is refused")
def step_page_refused(context):
    _ok(context.connections_list.refused_problem())


@then('it lists "{name:CText}", used by "{used_by:CText}", with {settings:d} of {settings_total:d} settings set, '
      "{secrets:d} of {secrets_total:d} secrets set, and no test yet")  # fmt: skip
def step_it_lists(context, name, used_by, settings, settings_total, secrets, secrets_total):
    _ok(context.connections_list.lists_problem(name, used_by, (settings, settings_total), (secrets, secrets_total)))


@then('it shows the {setting:CSetting} "{value:CText}" from "{source:CText}"')
@then('the page shows the {setting:CSetting} "{value:CText}" from "{source:CText}"')
def step_shows_from(context, setting, value, source):
    _ok(context.connection_page.shows_from_problem(setting, value, source))


@then('the page shows the {setting:CSetting} "{value:CText}" from the operator, with who and when')
def step_shows_from_operator(context, setting, value):
    _ok(context.connection_page.shows_operator_problem(setting, value))


@then('it shows the secret "{secret:CText}" as "{state:CText}"')
def step_shows_secret(context, secret, state):
    _ok(context.connection_page.shows_secret_problem(secret, state))


@then('the page shows the secret "{secret:CText}" as "{state:CText}", with who set it and when')
def step_shows_secret_changed(context, secret, state):
    _ok(context.connection_page.shows_secret_changed_problem(secret, state))


@then('no page source, log line or audit record holds "{value:CText}"')
def step_nowhere_in_pages(context, value):
    places = cpages.sources_holding(value, context.connections_list, context.connection_page)
    places += context.connections.places_holding(value)
    assert not places, "%r is held in: %s" % (value, "; ".join(places))


@then("the page says every change to a connection needs a reason")
def step_page_needs_reason(context):
    _ok(context.connection_page.refused_for_no_reason())


@then("the second's page says someone else changed the {setting:CSetting} since it was read")
def step_second_refused(context, setting):
    _ok(context.connection_page.refused_as_changed_since_read(setting))


@then("the server receives one change")
def step_one_change(context):
    received = context.connection_page.posts
    assert len(received) == 1, "the server received %d changes: %r" % (len(received), received)


@then('the {setting:CSetting} of "{name:CText}" is at version {version:d}')
def step_at_version(context, setting, name, version):
    shown = context.connections.read_version(name, setting)
    assert shown == version, "the %s of %s is at version %d, not %d" % (setting, name, shown, version)


@then('the page shows "Testing…"')
def step_shows_testing(context):
    _ok(context.connection_page.shows_testing_problem())


@then("the page then shows the last test as OK, with its time")
def step_last_test_ok_on_page(context):
    _ok(context.connection_page.last_test_problem())


@then("the page then shows the last test as failed, saying the ERP refused the key, with its time")
def step_last_test_failed_on_page(context):
    _ok(context.connection_page.last_test_problem(failed_saying=cp.ERP_REFUSED))


@then('the page says no running worker hosts a package that uses "{name:CText}"')
def step_no_worker_refusal(context, name):
    _ok(context.connection_page.no_worker_problem(name))


@then("no test is queued")
def step_no_test_queued(context):
    queued = context.connection_page.tests_queued(context.tested)
    assert queued == 0, "%d tests of %s queued" % (queued, context.tested)


@then('one test of "{name:CText}" is queued')
def step_one_test_queued(context, name):
    queued = context.connection_page.tests_queued(name)
    assert queued == 1, "%d tests of %s queued" % (queued, name)
