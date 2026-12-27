"""Steps of the connections capability for a connection made by a connector
package: its read and write sides, set apart (`fcon connections set-secret
shop-till write.api-key`), a call stopped when its side is not set, and the
package's self-check run by testing the connection.

The connection is the till connector package's "shop-till", used by the flow
package "shop-flows" (pages/connector_project.py); the commands and what they
print are pages/connection_commands.py's. Testing a connection and a run of
the flow that reads are steps shared with the other connections scenarios
(connections_steps.py), which hand the till's connection to the same page
objects.

Every quoted value is an SText: text with no quote in it; a side is read or
write."""

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import connector_packages as cpk
from pages import connector_project as kp


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"read|write")
def _side(text):
    """A connection's side."""
    return text


register_type(SText=_text, SSide=_side)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given == expected, "the suite's %s is %r, not %r" % (what, expected, given)


# -- the flow package and the till connection's sides ---------------------------------


@given('"{package_version:SText}" has been recorded, reading the stream "{stream:SText}" and writing the operation '
       '"{operation:SText}" of the till connector package through the connection "{name:SText}"')  # fmt: skip
def step_recorded_reading_and_writing(context, package_version, stream, operation, name):
    _is((stream, operation, name), (cpk.INVOICES, cpk.PRICES, cpk.TILL_CONNECTION), "stream, operation and connection")
    _is(package_version, "%s %s" % (kp.PACKAGE, kp.FIRST_VERSION), "flow package")
    context.connector_project.ensure_recorded()


@given('only the read side of "{name:SText}" has been set')
def step_only_read_side(context, name):
    _is(name, cpk.TILL_CONNECTION, "connection")
    context.connector_project.give_read_side()


@given('only the read side of "{name:SText}" has been set, with a key the till accepts')
def step_only_read_side_accepted(context, name):
    _is(name, cpk.TILL_CONNECTION, "connection")
    context.connector_project.give_read_side(cpk.READ_KEY)


@given('both sides of "{name:SText}" have been set with keys the till accepts')
def step_both_sides(context, name):
    _is(name, cpk.TILL_CONNECTION, "connection")
    context.connector_project.give_both_sides()


@given('both sides of "{name:SText}" have been set, and the operation "{operation:SText}" has no write that changes '
       "nothing")  # fmt: skip
def step_both_sides_operation_without_harmless_write(context, name, operation):
    _is(name, cpk.TILL_CONNECTION, "connection")
    assert operation in cpk.WITHOUT_HARMLESS_WRITE, "the suite's till package can check %s without writing" % operation
    context.connector_project.give_both_sides()


@given('both sides of "{name:SText}" have been set with the same key')
def step_both_sides_same_key(context, name):
    _is(name, cpk.TILL_CONNECTION, "connection")
    context.connector_project.give_both_sides(shared=True)


@given('the operator has set the read side\'s "{secret:SText}" of "{name:SText}" to "{read_key:SText}" and the write '
       'side\'s to "{write_key:SText}"')  # fmt: skip
def step_has_set_both_sides_to(context, secret, name, read_key, write_key):
    _is((secret, name), (cpk.TILL_SECRET, cpk.TILL_CONNECTION), "secret and connection")
    context.connector_project.give_side(kp.READ, read_key)
    context.connector_project.give_side(kp.WRITE, write_key)


# -- what the operator does, and a run that delivers ---------------------------------------


@when('the operator sets the {side:SSide} side\'s secret "{secret:SText}" of "{name:SText}", giving the reason '
      '"{reason:SText}"')  # fmt: skip
def step_sets_side_secret(context, side, secret, name, reason):
    _is((secret, name), (cpk.TILL_SECRET, cpk.TILL_CONNECTION), "secret and connection")
    value = cpk.WRITE_KEY if side == kp.WRITE else cpk.READ_KEY
    result = context.connector_project.set_side_secret(side, value, reason)
    assert result.ended_well(), "setting the %s side's secret did not work: %r" % (side, result)


@when('a run of the flow that sends prices through the operation "{operation:SText}" delivers them')
def step_run_delivers_prices(context, operation):
    _is(operation, cpk.PRICES, "operation")
    context.connector_project.run_prices()


# -- what is shown -------------------------------------------------------------------------


@then('the connection "{name:SText}" shows the {side:SSide} side\'s "{secret:SText}" as set')
def step_shows_side_secret_set(context, name, side, secret):
    _ok(context.connections.shows_side_secret(name, side, secret, is_set=True))


@then('it shows the {side:SSide} side\'s "{secret:SText}" as not set')
def step_shows_side_secret_not_set(context, side, secret):
    _ok(context.connections.shows_side_secret(cpk.TILL_CONNECTION, side, secret, is_set=False))


@then('the list of connections shows "{name:SText}" with {done:d} of {total:d} secrets set')
def step_list_counts_secrets(context, name, done, total):
    _ok(context.connections.lists_secrets_set(name, (done, total)))


# -- a call stopped before it is made ------------------------------------------------------


@then('the delivery fails with "{reason:SText}", naming the connection "{name:SText}"')
def step_delivery_fails(context, reason, name):
    _ok(context.connector_project.delivery_failed_saying(reason, name))


@then("the till system was not called")
def step_till_not_called(context):
    _ok(context.connector_project.till_not_called())


# -- the self-check --------------------------------------------------------------------------


@then('the test says OK, with a line each: the read side signed in, the write side signed in, the stream '
      '"{stream:SText}" read, the operation "{operation:SText}" checked without writing')  # fmt: skip
def step_test_ok_every_line(context, stream, operation):
    commands = context.connections
    lines = {commands.side_part(kp.READ): cc.LINE_OK, commands.side_part(kp.WRITE): cc.LINE_OK,
             commands.stream_part(stream): cc.LINE_OK, commands.operation_part(operation): cc.LINE_OK}  # fmt: skip
    _ok(commands.test_said_ok_with(lines))


@then("the till system holds the same prices as before")
def step_same_prices(context):
    _ok(context.connector_project.prices_unchanged())


@then('the test says OK, with the read side signed in, the stream "{stream:SText}" read, and the write side not '
      "configured")  # fmt: skip
def step_test_ok_read_side_only(context, stream):
    commands = context.connections
    lines = {commands.side_part(kp.READ): cc.LINE_OK, commands.stream_part(stream): cc.LINE_OK,
             commands.side_part(kp.WRITE): cc.LINE_NOT_CONFIGURED}  # fmt: skip
    _ok(commands.test_said_ok_with(lines))


@then('the line for the operation "{operation:SText}" says it was not tried, because it can\'t be checked without '
      "writing")  # fmt: skip
def step_operation_not_tried(context, operation):
    commands = context.connections
    _ok(commands.line_says(commands.operation_part(operation), cc.LINE_NOT_TRIED, cc.CANT_CHECK_WITHOUT_WRITING))


@then("the test says OK with a warning that writes are not separated from reads")
def step_test_warns_shared_key(context):
    _ok(context.connections.test_warned(cc.NOT_SEPARATED))


@then("the test says OK on both sides, with no warning that writes are not separated from reads")
def step_test_ok_unwarned(context):
    commands = context.connections
    _ok(commands.test_said_ok_with({commands.side_part(side): cc.LINE_OK for side in cc.SIDES}))
    _ok(commands.test_not_warned(cc.NOT_SEPARATED))


# -- a read given only its side ---------------------------------------------------------------


@then('the read used the key "{key:SText}"')
def step_read_used_key(context, key):
    _ok(context.connector_project.read_used_key(key))


@then('the read was never given "{key:SText}"')
def step_read_never_given(context, key):
    _ok(context.connector_project.read_never_given(key))
