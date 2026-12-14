"""Steps of the run-monitoring capability: the overview, the runs, a run, a task and a run's log."""

from behave import given, then, when

PAGE_OF_RUNS = 25
PAGE_OF_KEYS = 50
FAST_ENOUGH_S = 2.0
HOUR_MIN = 60
DAY_MIN = 24 * 60


def _keys(first, last):
    return ["order-%02d" % number for number in range(first, last + 1)]


def _run_with_read(context, flow, attempts):
    """A running run of the flow with a read whose attempts are played: the run's and the read's ids."""
    run_id = context.run_monitoring.run_of(flow, "running")
    read_id = context.run_monitoring.task_of(run_id, "read", attempts)
    context.run_id, context.read_id = run_id, read_id
    return run_id, read_id


# -- the overview -----------------------------------------------------------------------


@given('the flow "{flow}" has a run that failed an hour ago and one that failed two days ago')
def step_two_failed_runs(context, flow):
    context.run_monitoring.run_of(flow, "failed", HOUR_MIN + 5, HOUR_MIN)
    context.run_monitoring.run_of(flow, "failed", 2 * DAY_MIN + 5, 2 * DAY_MIN)


@given('the flow "{flow}" has a run that failed an hour ago')
def step_failed_an_hour_ago(context, flow):
    context.run_id = context.run_monitoring.run_of(flow, "failed", HOUR_MIN + 5, HOUR_MIN)


@given("one worker is alive")
def step_worker_alive(context):
    context.run_monitoring.live_worker()


@given("{count:d} read tasks wait to run")
def step_reads_wait(context, count):
    context.run_monitoring.waiting_reads("orders", count)


@when("the user opens the overview")
def step_open_overview(context):
    context.run_monitoring.open_overview()


@then("the overview shows {count:d} run failed in the last 24 hours")
def step_failed_count(context, count):
    shown = context.run_monitoring.tile("failed-runs")
    assert shown == str(count), "the overview shows %r runs failed, not %d" % (shown, count)


@then("it shows {alive:d} worker alive of {total:d}")
def step_workers_alive(context, alive, total):
    shown = context.run_monitoring.tile("workers")
    assert shown == "%d of %d" % (alive, total), "the overview shows %r workers alive" % shown


@then("it shows {count:d} tasks waiting, all of them reads")
def step_waiting_reads(context, count):
    shown = context.run_monitoring.tile("waiting")
    assert shown == str(count), "the overview shows %r tasks waiting, not %d" % (shown, count)
    by_kind = context.run_monitoring.waiting_by_kind()
    assert by_kind == {"plan": 0, "read": count, "seal": 0, "deliver": 0}, "waiting by kind: %r" % by_kind


@when("the user opens that run from the overview's list of runs that failed lately")
def step_open_from_overview(context):
    context.run_monitoring.open_overview()
    context.run_monitoring.open_failed_lately(context.run_id)


@then("the user sees that run, failed")
def step_sees_failed_run(context):
    at, why = context.run_monitoring.at_run(context.run_id)
    assert at, why
    state = context.run_monitoring.run_state()
    assert state == "failed", "the run shows %r, not failed" % state


# -- the runs ---------------------------------------------------------------------------


@given('the flow "{flow}" has {count:d} runs')
def step_many_runs(context, flow, count):
    for minutes_ago in range(count, 0, -1):  # the oldest first: the newest made last
        context.run_monitoring.run_of(flow, "succeeded", minutes_ago, minutes_ago)


@when("the user opens the runs")
def step_open_runs(context):
    context.run_monitoring.open_runs()


@then("the user sees the newest 25 runs, newest first")
def step_newest_page(context):
    newest_first = list(reversed(context.run_monitoring.order))
    listed = context.run_monitoring.listed_runs()
    assert listed == newest_first[:PAGE_OF_RUNS], "listed %r, expected %r" % (listed, newest_first[:PAGE_OF_RUNS])
    context.seen_runs = listed


@then("going on to older runs shows the other {count:d}, none of them twice")
def step_older_page(context, count):
    newest_first = list(reversed(context.run_monitoring.order))
    context.run_monitoring.go_to_older_runs()
    listed = context.run_monitoring.listed_runs()
    assert listed == newest_first[PAGE_OF_RUNS:], "the older page lists %r, expected %r" % (
        listed, newest_first[PAGE_OF_RUNS:])  # fmt: skip
    assert len(listed) == count and not set(listed) & set(context.seen_runs), "a run shown twice: %r" % listed
    assert not context.run_monitoring.has_older_runs(), "a link to older runs after the oldest"


@given('the flow "{flow}" has a run that succeeded and one that failed')
def step_succeeded_and_failed(context, flow):
    context.run_monitoring.run_of(flow, "succeeded", 10, 9)
    context.failed_run = context.run_monitoring.run_of(flow, "failed", 8, 7)


@given('the flow "{flow}" has a run that failed')
def step_other_flow_failed(context, flow):
    context.run_monitoring.run_of(flow, "failed", 6, 5)


@when('the user narrows the runs to the flow "{flow}" and the state {state}')
def step_narrow_runs(context, flow, state):
    context.run_monitoring.open_runs()
    context.run_monitoring.narrow(flow, state)


@then('the user sees only the failed run of "{flow}"')
def step_only_failed_run(context, flow):
    listed = context.run_monitoring.listed_runs()
    assert listed == [context.failed_run], "listed %r, expected only %s" % (listed, context.failed_run)


# -- a run --------------------------------------------------------------------------------


@given('a run of "{flow}" whose plan succeeded at its first try and whose read was retried once, after "{error}"')
def step_plan_and_retried_read(context, flow, error):
    context.run_id = context.run_monitoring.run_of(flow, "running")
    plan_id = context.run_monitoring.task_of(context.run_id, "plan", [])
    context.read_id = context.run_monitoring.task_of(
        context.run_id, "read", [{"end": "retried: %s" % error}, {"end": "done"}])  # fmt: skip
    context.run_monitoring.play(plan_id, "plan", [{"end": "done"}])  # last: a plan's end can end its run


@when("the user opens the run")
def step_open_the_run(context):
    context.run_monitoring.open_run(context.run_id)


@then("the plan task shows as one line saying it planned the run")
def step_plan_one_line(context):
    planned, why = context.run_monitoring.planned_in_one_line()
    assert planned, why


@then('the read task shows {tries:d} tries and why it was retried: "{error}"')
def step_read_row(context, tries, error):
    rows = context.run_monitoring.task_rows("read")
    assert len(rows) == 1, "read rows: %r" % rows
    assert rows[0]["tries"] == str(tries) and error in rows[0]["error"], "the read's row: %r" % rows[0]


# -- a task ---------------------------------------------------------------------------------


@given('a run of "{flow}" whose read was retried once, after "{error}", and then succeeded')
def step_retried_then_done(context, flow, error):
    _run_with_read(context, flow, [{"end": "retried: %s" % error}, {"end": "done"}])


@when("the user opens the read task")
def step_open_read(context):
    context.run_monitoring.open_task(context.run_id, context.read_id)


@then('the user sees 2 attempts: the first retried with "{error}", the second done')
def step_two_attempts(context, error):
    attempts = context.run_monitoring.attempts()
    assert len(attempts) == 2, "attempts: %r" % attempts
    first, second = attempts
    assert first["try"] == "1" and first["outcome"] == "retried" and error in first["error"], "first: %r" % first
    assert second["try"] == "2" and second["outcome"] == "done" and not second["error"], "second: %r" % second


@given('a run of "{flow}" whose read read 60 records, keyed "order-01" to "order-60"')
def step_sixty_records(context, flow):
    _, read_id = _run_with_read(context, flow, [{"end": "done"}])
    context.run_monitoring.records_of(read_id, _keys(1, 60))


@then('the user sees the keys "order-01" to "order-50"')
def step_first_keys(context):
    keys = context.run_monitoring.keys()
    assert keys == _keys(1, 50), "the keys shown: %r" % keys


@then('going on shows "order-51" to "order-60"')
def step_more_keys(context):
    context.run_monitoring.go_to_more_keys()
    keys = context.run_monitoring.keys()
    assert keys == _keys(51, 60), "the next keys shown: %r" % keys


@then("no record's values are shown")
def step_no_values(context):
    shown, why = context.run_monitoring.shows_values()
    assert not shown, why


@given('a run of "{flow}" whose read logged "{first}" and then "{second}"')
def step_read_logged_two(context, flow, first, second):
    _run_with_read(context, flow, [{"logs": [["INFO", first], ["INFO", second]]}])


@then('the user sees its log: "{first}", then "{second}"')
def step_task_log(context, first, second):
    messages = context.run_monitoring.log_messages()
    assert messages == [first, second], "the task's log: %r" % messages


# -- a run's log ------------------------------------------------------------------------------


@given('a run of "{flow}" whose read logged "{read_line}" and whose delivery to "{route}" logged "{delivery_line}"')
def step_read_and_delivery_logged(context, flow, read_line, route, delivery_line):
    _run_with_read(context, flow, [{"logs": [["INFO", read_line]]}])
    context.delivery_id = context.run_monitoring.task_of(
        context.run_id, "deliver", [{"logs": [["INFO", delivery_line]]}], route=route)  # fmt: skip


@when("the user opens the run's log")
def step_open_log(context):
    context.log_took = context.run_monitoring.open_log(context.run_id)


@then('the user sees "{read_line}" from the read, then "{delivery_line}" from the delivery to "{route}"')
def step_whole_log(context, read_line, delivery_line, route):
    messages = context.run_monitoring.log_messages()
    assert messages == [read_line, delivery_line], "the run's log: %r" % messages
    names = [name for name, _ in context.run_monitoring.log_tasks()]
    assert names[0].startswith("Read") and names[1].startswith("Deliver to %s" % route), "the lines' tasks: %r" % names


@then("each line leads to its task")
def step_lines_lead_to_tasks(context):
    leads_to = [task for _, task in context.run_monitoring.log_tasks()]
    assert leads_to == [context.read_id, context.delivery_id], "the lines lead to %r" % leads_to


@given('a run of "{flow}" whose read logged "{line}" and the warning "{warning}"')
def step_read_logged_warning(context, flow, line, warning):
    _run_with_read(context, flow, [{"logs": [["INFO", line], ["WARNING", warning]]}])


@when("the user narrows the run's log to warnings and errors")
def step_narrow_log(context):
    context.run_monitoring.open_log(context.run_id)
    context.run_monitoring.narrow_to_problems()


@then('the user sees "{shown}" and not "{left_out}"')
def step_only_problems(context, shown, left_out):
    messages = context.run_monitoring.log_messages()
    assert messages == [shown], "the narrowed log shows %r" % messages
    assert left_out not in messages


@given('a run of "{flow}" whose read logged 5,000 lines')
def step_long_log(context, flow):
    context.line_count = 5000
    _run_with_read(context, flow, [{"numbered": context.line_count}])


@then("the first page shows within 2 seconds")
def step_fast_enough(context):
    assert context.log_took <= FAST_ENOUGH_S, "the first page took %.2f s" % context.log_took
    context.log_seen = context.run_monitoring.log_messages()
    assert context.log_seen, "the first page shows no line"


@then("going on shows the next lines, none of them twice")
def step_next_lines(context):
    seen = list(context.log_seen)
    while context.run_monitoring.has_more_lines():
        context.run_monitoring.go_to_more_lines()
        seen.extend(context.run_monitoring.log_messages())
    assert len(seen) == len(set(seen)), "%d lines shown, %d of them different" % (len(seen), len(set(seen)))
    expected = ["line %05d" % number for number in range(1, context.line_count + 1)]
    assert seen == expected, "the pages showed %d lines, from %r to %r" % (len(seen), seen[:1], seen[-1:])


# -- a secret ------------------------------------------------------------------------------------


@given('a run of "{flow}" whose read, given the API key "{key}", logged "{line}"')
def step_read_logged_key(context, flow, key, line):
    context.secret = key
    _run_with_read(context, flow, [{"logs": [["INFO", line]], "secret": key}])


@then('its log line does not show "{key}"')
def step_key_not_shown(context, key):
    messages = context.run_monitoring.log_messages()
    assert len(messages) == 1, "the task's log: %r" % messages
    assert key not in context.run_monitoring.body_text(), "the page shows the key: %r" % messages


@then("it shows the key as masked")
def step_key_masked(context):
    messages = context.run_monitoring.log_messages()
    assert messages and context.run_monitoring.masked_in(messages[0]), "the line reads %r" % messages


# -- another tenant ------------------------------------------------------------------------------


@given("another tenant has a run of its own")
def step_other_tenant_run(context):
    context.other_run = context.run_monitoring.other_tenant_run("orders")


@when("the user types the address of that run")
def step_type_other_run(context):
    context.not_found_page.open(context.run_monitoring.signed_in_address_of_run(context.other_run))


@then("that run is not in the user's list of runs")
def step_not_listed(context):
    context.run_monitoring.open_runs()
    listed = context.run_monitoring.listed_runs()
    assert context.other_run not in listed, "the other tenant's run %s is listed" % context.other_run


# -- reload ---------------------------------------------------------------------------------------


@given('the user has a run of "{flow}" open while it runs')
def step_running_run_open(context, flow):
    context.run_id = context.run_monitoring.run_of(flow, "running")
    context.run_monitoring.open_run(context.run_id)
    state = context.run_monitoring.run_state()
    assert state == "running", "the run shows %r before it ends" % state


@given("the run then succeeds")
def step_run_succeeds(context):
    context.run_monitoring.change_state(context.run_id, "succeeded")


@when("the user reloads the run")
def step_reload_run(context):
    context.run_monitoring.reload()


@then("the user sees the run succeeded")
def step_sees_succeeded(context):
    at, why = context.run_monitoring.at_run(context.run_id)
    assert at, why
    state = context.run_monitoring.run_state()
    assert state == "succeeded", "the run shows %r after reloading" % state


@given("the user has the runs open")
def step_runs_open(context):
    context.run_monitoring.open_runs()


@when("the user double-clicks the reload button")
def step_double_click_reload(context):
    context.run_monitoring.double_click_reload()


@then("the server gets one request")
def step_one_request(context):
    sent = context.run_monitoring.requests
    assert len(sent) == 1, "%d requests sent: %r" % (len(sent), sent)


@then("the button shows it is busy until the answer comes")
def step_busy_until_answer(context):
    problems = context.run_monitoring.busy_problems()
    assert not problems, "; ".join(problems)
