"""Steps of the run actions on the dashboard's run pages (run-monitoring): Run now, Cancel run and Retry
(pages/run_actions.py), on the scenario's own dashboard, whose runs and tasks pages/run_monitoring.py
makes.

Who is signed in ("an operator is signed in to the dashboard", "a viewer ...", "..., the server slow
to answer") is in connection_pages_steps.py. CText (a quoted value without a quote) is registered
there.
"""

from behave import given, then, when

from pages import connection_pages as cpages
from pages import run_actions as ra

FAILED_DELIVERY = "failed: the warehouse refused the block"
DELIVERY_ROUTE = "warehouse"


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


# -- the dashboard and its work ---------------------------------------------------------


@given('the flow "{flow:CText}" has been recorded')
def step_flow_recorded(context, flow):
    context.run_actions.record_flow(flow)


@given("the server runs as a protected environment")
def step_protected(context):
    context.dashboard.run_as_protected()


@given('a run of "{flow:CText}" is running')
def step_run_running(context, flow):
    context.dashboard.start()  # the run is made on the dashboard's own database
    context.run_id = context.run_monitoring.run_of(flow, "running")


@given('a deliver task of "{flow:CText}" has failed')
def step_deliver_failed(context, flow):
    context.dashboard.start()
    context.run_id = context.run_monitoring.run_of(flow, "running")
    context.task_id = context.run_monitoring.task_of(context.run_id, "deliver", [{"end": FAILED_DELIVERY}],
                                                     route=DELIVERY_ROUTE)  # fmt: skip


@given("two operators have the task's page open")
def step_two_operators_task_open(context):
    context.dashboard.sign_in_two_operators()
    for who in (cpages.FIRST_OPERATOR, cpages.SECOND_OPERATOR):
        context.run_actions.as_person(who)
        context.run_actions.open_task(context.run_id, context.task_id)


@given("the first retries it")
def step_first_retries(context):
    context.run_actions.as_person(cpages.FIRST_OPERATOR)
    context.run_actions.retry(context.run_id, context.task_id, reopen=False)
    _ok(context.run_actions.state_shown_problem(
        lambda: context.run_actions.open_task(context.run_id, context.task_id), "queued"))  # fmt: skip


# -- what the person does -----------------------------------------------------------------


@when('the operator presses Run now on the runs of "{flow:CText}"')
def step_run_now(context, flow):
    context.run_actions.run_now(flow)


@when('the operator double-clicks Run now on the runs of "{flow:CText}"')
def step_double_click_run_now(context, flow):
    context.run_actions.double_click_run_now(flow)


@when("the operator cancels the run on its page")
@when("the operator cancels the run on its page, giving no reason")
def step_cancel(context):
    context.run_actions.cancel(context.run_id)


@when("the operator retries the task on its page")
def step_retry(context):
    context.run_actions.retry(context.run_id, context.task_id)


@when("the second retries it")
def step_second_retries(context):
    context.run_actions.as_person(cpages.SECOND_OPERATOR)
    context.run_actions.retry(context.run_id, context.task_id, reopen=False)  # the page as it was read


@when("the viewer opens the run's page")
def step_viewer_opens_run(context):
    context.run_actions.open_run(context.run_id)


# -- what the pages show --------------------------------------------------------------------


@then('the runs of "{flow:CText}" show a new queued run, started by hand')
def step_new_queued_run(context, flow):
    _ok(context.run_actions.at_new_run_problem(flow))
    listed = context.run_actions.runs_listed(flow)
    expected = [{"flow": flow, "started by": ra.STARTED_BY_HAND, "state": "queued"}]
    assert listed == expected, "the runs of %s: %r, expected %r" % (flow, listed, expected)


@then("the audit log records the run started by the operator")
def step_audit_run_started(context):
    _ok(context.run_actions.audit_run_started_problem(cpages.OPERATOR[0]))


@then("the server receives one start")
def step_one_start(context):
    received = context.run_actions.posts
    assert len(received) == 1, "the server received %d starts: %r" % (len(received), received)


@then('the runs of "{flow:CText}" show one run started by hand')
def step_one_run_by_hand(context, flow):
    listed = context.run_actions.runs_listed(flow)
    by_hand = [run for run in listed if run["started by"] == ra.STARTED_BY_HAND]
    assert len(by_hand) == 1, "the runs of %s: %r" % (flow, listed)


@then("the run's page shows it {state:w}")
def step_run_shows(context, state):
    _ok(context.run_actions.state_shown_problem(lambda: context.run_actions.open_run(context.run_id), state))


@then("the task's page shows it {state:w}")
def step_task_shows(context, state):
    _ok(context.run_actions.state_shown_problem(
        lambda: context.run_actions.open_task(context.run_id, context.task_id), state))  # fmt: skip


@then("the page says a reason is needed in this environment")
def step_reason_needed(context):
    _ok(context.run_actions.refused_for_no_reason())


@then("the second's page says someone else changed the task since it was read")
def step_second_refused_task(context):
    _ok(context.run_actions.refused_as_changed_since_read())


@then("the page shows no Cancel run")
def step_no_cancel(context):
    _ok(context.run_actions.shows_no_button(ra.CANCEL_RUN))


@then("a cancel the viewer sends is refused")
def step_viewer_cancel_refused(context):
    _ok(context.run_actions.not_allowed_problem(context.run_actions.cancel_by_hand(context.run_id)))
    _ok(context.run_actions.state_shown_problem(lambda: context.run_actions.open_run(context.run_id), "running"))
