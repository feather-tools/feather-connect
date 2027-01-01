"""Steps of the flow-library capability: what a developer writes with the flow
library and what it does with that code (pages/flow_code.py); recording the
catalog it wrote, and listing it, through pages/catalog_commands.py.

Every quoted value is a Code: text with no quote in it, so a step's line never
matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages.flow_code import (
    GIVE_A_WHOLE_NUMBER,
    INSTALL,
    NAME_THE_KEY,
    NO_KEY,
    NO_WRITE_MODE,
    SET_A_WRITE_MODE,
    SLICES_WITH_PARENT,
    TARGETS,
    UPDATE_OR_LEAVE_OUT,
)


@parse.with_pattern(r'[^"]+')
def _code(text):
    return text


register_type(Code=_code)


def _ok(problem):
    assert problem is None, problem


# -- Given -----------------------------------------------------------------


@given('the developer has written the flow "{flow:Code}": the dataset "{dataset:Code}" keyed by "{key:Code}", split '
       'by the day of "{day_of:Code}", its changes found by "{cursor:Code}", sent to the destinations "{first:Code}" '
       'and "{second:Code}"')  # fmt: skip
def step_written_flow(context, flow, dataset, key, day_of, cursor, first, second):
    context.flow_code.written_flow(flow, dataset, key, day_of, cursor, [first, second])


@given('the developer has written the flow "{flow:Code}", whose destination "crm" has a batch size, a whole number '
       'of {default:d} by default, and the secret "{secret:Code}", which has no value anywhere')  # fmt: skip
def step_batch_size_and_secret(context, flow, default, secret):
    context.flow_code.written_flow(flow)
    context.flow_code.crm_settings(batch_size=default, secret=secret)


@given('the developer has written the flow "{flow:Code}", whose destination "crm" has a batch size, a whole number '
       'of {default:d} by default, and a region, "{first:Code}" or "{second:Code}", "{region:Code}" by default')  # fmt: skip
def step_batch_size_and_region(context, flow, default, first, second, region):
    context.flow_code.written_flow(flow)
    context.flow_code.crm_settings(batch_size=default, region=([first, second], region))


@given('the developer has written the flow "{flow:Code}", whose destination "crm" has a batch size, a whole number '
       "of {default:d} by default")  # fmt: skip
def step_batch_size(context, flow, default):
    context.flow_code.written_flow(flow)
    context.flow_code.crm_settings(batch_size=default)


@given('the developer has written the flow "{flow:Code}", whose destination "crm" has the secret "{secret:Code}"')
def step_secret(context, flow, secret):
    context.flow_code.written_flow(flow)
    context.flow_code.crm_settings(secret=secret)


@given('the developer has written the flow "{flow:Code}", whose destination "crm" can do without the secret '
       '"{secret:Code}"')  # fmt: skip
def step_optional_secret(context, flow, secret):
    context.flow_code.written_flow(flow)
    context.flow_code.crm_settings(secret=secret, secret_optional=True)


@given('the developer has written the flow "{flow:Code}", its dataset "{dataset:Code}" declared without a key')
def step_without_key(context, flow, dataset):
    context.flow_code.written_flow(flow, dataset)
    context.flow_code.without_key()


@given('the developer has written the flow "{flow:Code}", whose own destination "crm" doesn\'t say how it writes')
def step_no_write_mode(context, flow):
    context.flow_code.written_flow(flow, destinations=["crm"])
    context.flow_code.crm_says_no_write_mode()


@given('the developer has written the flow "{flow:Code}", whose own destination "crm" replaces whole slices and '
       "waits for a parent")  # fmt: skip
def step_slices_with_parent(context, flow):
    context.flow_code.written_flow(flow, destinations=["crm"])
    context.flow_code.crm_replaces_slices_with_parent()


@given('the developer has written the flow "{flow:Code}", its dataset "{dataset:Code}" declaring the shape: '
       '"{first:Code}" a whole number, "{second:Code}" a decimal')  # fmt: skip
def step_shape(context, flow, dataset, first, second):
    context.flow_code.written_flow(flow, dataset)
    context.flow_code.declares_shape([(first, "a whole number"), (second, "a decimal")])


@given('the developer has written the flow "{flow:Code}", its dataset "{dataset:Code}" declaring the shape: '
       '"{first:Code}" a whole number, "{second:Code}" a decimal, and that an invalid record fails the read')  # fmt: skip
def step_shape_failing_the_read(context, flow, dataset, first, second):
    context.flow_code.written_flow(flow, dataset)
    context.flow_code.declares_shape([(first, "a whole number"), (second, "a decimal")], fails_read=True)


@given('the developer has written the flow "{flow:Code}" for contract {contract:d} of the flow library')
def step_for_contract(context, flow, contract):
    context.flow_code.written_flow(flow)
    context.flow_code.targets_contract(contract)


# -- When ------------------------------------------------------------------


@when('the developer writes the catalog of "{package_version:Code}" from that code and records it')
def step_write_and_record(context, package_version):
    result = context.flow_code.write_catalog(package_version)
    assert result.ended_well(), "expected the catalog to be written: %r" % result
    recorded = context.flow_code.record_written()
    assert recorded.ended_well(), "expected the catalog to be recorded: %r" % recorded


@when('the developer writes the catalog of "{package_version:Code}" from that code')
def step_write(context, package_version):
    context.flow_code.write_catalog(package_version)


@when('the settings of "{route:Code}" are read with its batch size set to {value:d} for the environment')
def step_read_with_number(context, route, value):
    context.flow_code.read_settings_with_batch_size(route, str(value))


@when('the settings of "{route:Code}" are read with its batch size set to "{text:Code}" for the environment')
def step_read_with_text(context, route, text):
    context.flow_code.read_settings_with_batch_size(route, text)


@when('the settings of "{route:Code}" are read with the value of "{secret:Code}" set for the environment')
def step_read_with_secret(context, route, secret):
    context.flow_code.read_settings_with_secret(route, secret)


@when('the settings of "{route:Code}" are read with no value of "{secret:Code}" anywhere')
def step_read_without_secret(context, route, secret):
    context.flow_code.read_settings(route)


@when("orders {first:d} and {second:d} are checked against that shape, order {without:d} without its total")
def step_check_shape(context, first, second, without):
    context.flow_code.check_shape([first, second], [without])


@when('the flow library checks the contract of "{package_version:Code}"')
def step_check_contract(context, package_version):
    context.flow_code.check_contract(package_version)


# -- Then ------------------------------------------------------------------


@then('the catalog lists the flow "{flow:Code}", the dataset "{dataset:Code}" and the routes "{first:Code}" and '
      '"{second:Code}", each from "{package_version:Code}"')  # fmt: skip
def step_catalog_lists(context, flow, dataset, first, second, package_version):
    expected = [("flow", flow), ("dataset", dataset), ("route", first), ("route", second)]
    _ok(context.catalog.lists_entries(expected, package_version))


@then('the catalog describes the batch size of the route "{route:Code}" as a whole number, {default:d} by default')
def step_describes_batch_size(context, route, default):
    assert context.flow_code.result.ended_well(), "expected the catalog to be written: %r" % context.flow_code.result
    _ok(context.flow_code.describes_setting(route, "batch size", "a whole number", default))


@then('it names the secret "{secret:Code}", without a value')
def step_names_secret(context, secret):
    _ok(context.flow_code.names_secret_without_value("shop-flows.crm", secret))


@then("the batch size in force is {value:d}, set by the {layer:w}")
def step_batch_size_in_force(context, value, layer):
    _ok(context.flow_code.in_force("batch size", value, layer))


@then('the region in force is "{value:Code}", set by the {layer:w}')
def step_region_in_force(context, value, layer):
    _ok(context.flow_code.in_force("region", value, layer))


@then("they are refused, saying the batch size set for the environment is not a whole number")
def step_refused_not_a_number(context):
    _ok(context.flow_code.refused_with(message_part="set for the environment"))
    _ok(context.flow_code.refused_with(message_part="not a whole number"))


@then("they say to give a whole number, such as {example:d}")
def step_say_give_a_number(context, example):
    _ok(context.flow_code.refused_with(fix_part=GIVE_A_WHOLE_NUMBER % example))


@then('the settings show the secret "{secret:Code}" masked, without its value')
def step_secret_masked(context, secret):
    _ok(context.flow_code.shows_secret_masked(secret))


@then('the settings are in force, with no secret "{secret:Code}"')
def step_no_secret(context, secret):
    _ok(context.flow_code.has_no_secret(secret))


@then('it is refused, saying the dataset "{dataset:Code}" has no key')
def step_refused_no_key(context, dataset):
    _ok(context.flow_code.refused_with(message_part=NO_KEY % dataset))


@then('it is refused, saying the destination "{destination:Code}" doesn\'t say how it writes')
def step_refused_no_write_mode(context, destination):
    _ok(context.flow_code.refused_with(message_part=NO_WRITE_MODE, where="destination %s" % destination))


@then('it says to give the destination a write mode of "{first:Code}", "{second:Code}" or "{third:Code}"')
def step_says_set_a_write_mode(context, first, second, third):
    _ok(context.flow_code.refused_with(fix_part=SET_A_WRITE_MODE % ", ".join((first, second, third))))


@then('it is refused, saying the route "{route:Code}" replaces whole slices and waits for a parent')
def step_refused_slices_with_parent(context, route):
    _ok(context.flow_code.refused_with(message_part=SLICES_WITH_PARENT, where="route %s" % route))


@then("it says to update by key or to leave out the parent")
def step_says_update_or_leave_out(context):
    for part in UPDATE_OR_LEAVE_OUT:
        _ok(context.flow_code.refused_with(fix_part=part))


@then("it says to name the field that identifies a record")
def step_says_name_the_key(context):
    _ok(context.flow_code.refused_with(fix_part=NAME_THE_KEY))


@then("order {order:d} goes on")
def step_goes_on(context, order):
    _ok(context.flow_code.goes_on(order))


@then("order {order:d} is set aside, because its total is missing")
def step_set_aside(context, order):
    _ok(context.flow_code.set_aside_because(order, "total"))


@then("the whole read fails, because the total of order {order:d} is missing")
def step_read_fails(context, order):
    _ok(context.flow_code.read_fails_because(order, "total"))


@then("it is refused, saying the package targets contract {stated:d} and this flow library supports contract "
      "{supported:d}")  # fmt: skip
def step_refused_contract(context, stated, supported):
    _ok(context.flow_code.refused_with(message_part=TARGETS % (stated, supported)))


@then("it says to install a flow library that supports contract {stated:d}")
def step_says_install(context, stated):
    _ok(context.flow_code.refused_with(fix_part=INSTALL % stated))


@then("it is accepted")
def step_accepted(context):
    assert context.flow_code.result.ended_well(), "expected it to be accepted: %r" % context.flow_code.result
