"""Steps of the dashboard's Flows pages (catalog-and-settings): the flows, a flow's switch, and its schedule
and time zone changed (pages/flow_pages.py), on the scenario's own dashboard, where the package "shop-flows"
is recorded and `fcon settings` runs (pages/catalog_commands.py).

Who is signed in is in connection_pages_steps.py; "the viewer is refused the page", which checks the page the
viewer opened last (`context.opened`), in package_pages_steps.py. CText (a quoted value without a quote) is
registered by the first; a FlowSetting is a setting changed on a flow's page, as the words name it."""

import parse
from behave import given, register_type, then, when

from pages.connection_pages import SECOND_OPERATOR
from support.world import THE_USER


@parse.with_pattern(r"schedule|time zone")
def _setting(text):
    """A flow's setting as the words name it."""
    return text


register_type(FlowSetting=_setting)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _well(result):
    """Fails the step with what the command said, when it did not end well."""
    assert result.ended_well(), repr(result)


# -- the flow and its settings --------------------------------------------------------------------


@given('"{package_version:CText}" has been recorded, its flow "{flow:CText}" with the schedule "{schedule:CText}"')
def step_recorded_with_schedule(context, package_version, flow, schedule):
    declared = context.catalog.definitions(package_version, schedules={flow: schedule})
    assert flow in [each["name"] for each in declared["flows"]], "the suite's %s has no flow %s" % (package_version, flow)
    _well(context.catalog.record(declared))
    context.scheduling.between_starts()  # the dashboard's server schedules too: no start of its own meanwhile


@given('the operator has set the schedule of "{flow:CText}" to "{schedule:CText}" and switched it on')
def step_set_and_switched_on(context, flow, schedule):
    _well(context.catalog.set(flow, "schedule", schedule))
    _well(context.catalog.set(flow, "switch", "on"))


@given('a run of "{flow:CText}" has succeeded')
def step_run_succeeded(context, flow):
    context.dashboard.start()  # the run is made on the dashboard's own database
    context.run_monitoring.run_of(flow, "succeeded")


@given('the operator has the schedule of "{flow:CText}" open on its page')
def step_schedule_open(context, flow):
    context.flow_page.start_edit(flow, "schedule")


@given('another operator has set the schedule of "{flow:CText}" to "{schedule:CText}"')
def step_another_has_set(context, flow, schedule):
    """On the flow's page, in a browser of their own."""
    context.dashboard.sign_in_another_operator()
    context.flow_page.as_person(SECOND_OPERATOR)
    context.flow_page.change(flow, "schedule", schedule)
    _ok(context.flow_page.shows_from_operator_problem("schedule", schedule))
    context.flow_page.as_person(THE_USER)


# -- what the person does ----------------------------------------------------------------------------


@when("the viewer opens the Flows page")
@when("the operator opens the Flows page")
def step_open_flows(context):
    context.opened = context.flows_page
    context.flows_page.open()


@when('the operator switches "{flow:CText}" on, on the Flows page')
def step_switch_on_in_list(context, flow):
    context.flows_page.switch(flow, on=True)


@when('the operator switches "{flow:CText}" off, on its page')
def step_switch_off_on_page(context, flow):
    context.flow_page.switch(flow, on=False)


@when('the operator double-clicks the switch of "{flow:CText}" on the Flows page')
def step_double_click_switch(context, flow):
    context.flows_page.double_click_switch(flow)


@when('the operator changes the {setting:FlowSetting} of "{flow:CText}" on its page to "{value:CText}"')
def step_change_setting(context, setting, flow, value):
    context.flow_page.change(flow, setting, value)


@when('the operator goes back to the code\'s {setting:FlowSetting} of "{flow:CText}" on its page')
def step_back_to_the_codes(context, setting, flow):
    context.flow_page.use_the_codes(flow, setting)


@when('the operator saves the {setting:FlowSetting} "{value:CText}"')
def step_save_open(context, setting, value):
    context.flow_page.save(setting, value)


# -- what the pages show -------------------------------------------------------------------------------


@then('a change of "{flow:CText}" the viewer sends is refused')
def step_viewer_change_refused(context, flow):
    """The switch, sent on; the flow is still off afterwards, with no value of an operator's."""
    _ok(context.flows_page.change_refused_problem(flow))
    values, shown = context.catalog.operator_values_shown(flow)
    assert not values, "the settings an operator set are %r\n%s" % (values, shown)


@then('it lists "{flow:CText}" of "{package_version:CText}", off, with the schedule "{schedule:CText}" from the code, '
      "never run")  # fmt: skip
def step_lists_never_run(context, flow, package_version, schedule):
    _ok(context.flows_page.lists_problem(flow, package_version, False, schedule, "the code"))


@then('it lists "{flow:CText}" of "{package_version:CText}", on, with the schedule "{schedule:CText}" from the '
      "operator, its last run {state:w}")  # fmt: skip
def step_lists_last_run(context, flow, package_version, schedule, state):
    _ok(context.flows_page.lists_problem(flow, package_version, True, schedule, "the operator", state))


@then('the Flows page shows "{flow:CText}" on')
def step_flows_page_shows_on(context, flow):
    _ok(context.flows_page.shows_switch_problem(flow, on=True))


@then('the settings of "{flow:CText}" show it "{value:CText}", set by the operator')
def step_settings_show_switch(context, flow, value):
    _ok(context.catalog.shows_setting(flow, "switch", value, "the operator"))


@then('"{flow:CText}" is on, changed once')
def step_on_changed_once(context, flow):
    _ok(context.flows_page.shows_switch_problem(flow, on=True))
    changes = context.audit_log.setting_changes("on")
    assert changes == ["on"], "the switch was changed %d times: %r" % (len(changes), changes)


@then("the page of the flow shows it off")
def step_flow_page_shows_off(context):
    _ok(context.flow_page.shows_switch_problem(on=False))


@then('the page of the flow shows the {setting:FlowSetting} "{value:CText}" from the code')
def step_flow_page_from_code(context, setting, value):
    _ok(context.flow_page.shows_from_code_problem(setting, value))


@then('the page of the flow shows the {setting:FlowSetting} "{value:CText}" from the operator, with who and when')
def step_flow_page_from_operator(context, setting, value):
    _ok(context.flow_page.shows_from_operator_problem(setting, value))


@then("the page of the flow says someone else changed the schedule since it was read")
def step_flow_page_changed(context):
    _ok(context.flow_page.refused_as_changed_since_read("schedule"))
