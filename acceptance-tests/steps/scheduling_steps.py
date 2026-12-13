"""Steps of the running-work capability about the scheduler (#44): a flow on a
schedule, switched on or off and paused, the servers scheduling it, and what
they started, seen with `fcon runs` and `fcon workers` (pages/scheduling.py).
The steps it shares with the workers' scenarios ("a worker for the package ...
is running", "a run of the flow ... is waiting", the dataset's versions) are in
running_work_steps.py.

Every quoted value is a Quoted: text with no quote in it, so a step's line
never matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

HALF_A_MINUTE_S = 30
A_DAY_S = 24 * 60 * 60
A_MINUTE_S = 60


@parse.with_pattern(r'[^"]+')
def _quoted(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Quoted=_quoted)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _scheduling(context):
    """The scenario's scheduling page object."""
    return context.scheduling


# -- Given -----------------------------------------------------------------


@given('the flow "{flow:Quoted}" runs on the schedule "{schedule:Quoted}" and is switched on')
def step_on_schedule_switched_on(context, flow, schedule):
    _scheduling(context).on_schedule(flow, schedule)
    _scheduling(context).switch(flow, on=True)


@given('the flow "{flow:Quoted}" runs on the schedule "{schedule:Quoted}"')
def step_on_schedule(context, flow, schedule):
    _scheduling(context).on_schedule(flow, schedule)


@given('the flow "{flow:Quoted}" is switched off')
def step_switched_off(context, flow):
    _scheduling(context).switch(flow, on=False)


@given('the flow "{flow:Quoted}" is switched on and paused for a day')
def step_switched_on_paused(context, flow):
    _scheduling(context).pause_for(flow, A_DAY_S)
    _scheduling(context).switch(flow, on=True)


@given('the flow "{flow:Quoted}" is paused until a minute from now')
def step_paused_a_minute(context, flow):
    _scheduling(context).pause_for(flow, A_MINUTE_S)


@given('the flow "{flow:Quoted}" last started on its schedule {hours:d} hours ago')
def step_last_started(context, flow, hours):
    _scheduling(context).last_started_hours_ago(flow, hours)


@given("two servers are running")
def step_two_servers(context):
    _scheduling(context).two_servers()


@given("the list of workers names the first server as scheduling")
def step_names_first(context):
    _ok(_scheduling(context).names_first())


# -- When ------------------------------------------------------------------


@when("a minute passes")
def step_a_minute_passes(context):
    _scheduling(context).time_passes(1)


@when("two minutes pass")
def step_two_minutes_pass(context):
    _scheduling(context).time_passes(2)


@when("the scheduler looks at the flow")
def step_scheduler_looks(context):
    _scheduling(context).scheduler_looks()


@when("the first server stops")
def step_first_server_stops(context):
    _scheduling(context).stop_first()


# -- Then ------------------------------------------------------------------


@then('a run of the flow "{flow:Quoted}" started by its schedule succeeds')
def step_scheduled_run_succeeds(context, flow):
    run_id = _scheduling(context).scheduled_run(flow)
    _ok(context.workers.run_succeeded(run_id))


@then('the list of runs shows a run of the flow "{flow:Quoted}" started by its schedule, skipped, "{reason:Quoted}"')
def step_shows_skipped(context, flow, reason):
    _ok(_scheduling(context).shows_skipped(flow, reason))


@then('no run of the flow "{flow:Quoted}" is waiting')
def step_none_waiting(context, flow):
    _ok(_scheduling(context).none_waiting(flow))


@then('the list of runs shows a start of the flow "{flow:Quoted}" skipped, "{reason:Quoted}", and a later start '
      "waiting to run")  # fmt: skip
def step_skipped_then_waiting(context, flow, reason):
    _ok(_scheduling(context).skipped_then_waiting(flow, reason))


@then('one run of the flow "{flow:Quoted}" started by its schedule is waiting')
def step_one_waiting(context, flow):
    _ok(_scheduling(context).scheduled_waiting(flow, 1))


@then('{count:d} starts of the flow "{flow:Quoted}" are skipped, "{reason:Quoted}"')
def step_starts_skipped(context, count, flow, reason):
    _ok(_scheduling(context).skipped_starts(flow, count, reason))


@then('each start of the flow "{flow:Quoted}" has exactly one run')
def step_one_run_per_start(context, flow):
    _ok(_scheduling(context).one_run_per_start(flow))


@then("the list of workers names one server as scheduling")
def step_names_one(context):
    _ok(_scheduling(context).names_one_of_ours())


@then("within half a minute the list of workers names the second server as scheduling")
def step_names_second(context):
    _ok(_scheduling(context).names_second(HALF_A_MINUTE_S))
