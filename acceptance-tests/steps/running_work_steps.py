"""Steps of the running-work capability: workers started with `fcon worker`,
stopped or killed, and seen with `fcon workers`; reads waiting for them, run,
hung, crashed or stopped; runs of a flow, from waiting to their deliveries,
and the waiting work by kind (pages/workers.py). Also the deployment step that
starts the standard setup and lists its worker (pages/standard_setup.py).
The newest-version-wins change adds reads in full that ask the source for what
they lacked (on the events project, pages/events_project.py) and a developer's
read killed part way (pages/data_commands.py).

Every quoted value is a Quoted: text with no quote in it, so a step's line
never matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp
from pages import events_project as ep
from pages.data_commands import day_of
from pages.workers import (
    CRASHES,
    DEFAULT_VERSION,
    HANGS,
    LOOKS_AROUND,
    MOMENTS_S,
    PLAN,
    REFUSES,
    RETURNED_NOTHING,
    TASK_KINDS,
    SLOW,
    SLOW_RECORDS,
    STALLS,
    other_dataset,
    package_of,
)

HALF_A_MINUTE_S = 30


@parse.with_pattern(r'[^"]+')
def _quoted(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Quoted=_quoted)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _workers(context):
    """The scenario's workers page object."""
    return context.workers


def _read_waiting(context, dataset, version=DEFAULT_VERSION):
    """A read of the dataset waiting on that version, its package recorded first if it is not yet."""
    _ok(_workers(context).ensure_in_catalog(package_of(dataset), version))
    return _workers(context).queue_read(dataset, version)


# -- Given -----------------------------------------------------------------


@given('the package "{package:Quoted}" version "{version:Quoted}" is in the catalog')
def step_in_catalog(context, package, version):
    _ok(_workers(context).in_catalog(package, version))


@given('a worker for the package "{package:Quoted}" is running')
def step_worker_running(context, package):
    _ok(_workers(context).in_catalog(package, DEFAULT_VERSION))
    _ok(_workers(context).running((package, DEFAULT_VERSION)))


@given('a read of the dataset "{dataset:Quoted}" is waiting to run on "{package:Quoted}" version "{version:Quoted}"')
def step_read_waiting(context, dataset, package, version):
    assert package_of(dataset) == package, "the test packages declare %s in %s" % (dataset, package_of(dataset))
    _read_waiting(context, dataset, version)


@given('a read of the dataset "{dataset:Quoted}" is waiting on version "{version:Quoted}"')
def step_read_waiting_on_version(context, dataset, version):
    _read_waiting(context, dataset, version)


@given('the only worker running hosts "{package:Quoted}" version "{version:Quoted}"')
def step_only_worker_hosts(context, package, version):
    _ok(_workers(context).ensure_in_catalog(package, version))
    _ok(_workers(context).running((package, version)))


@given('the source of the dataset "{dataset:Quoted}" holds {count:d} orders')
def step_source_holds(context, dataset, count):
    _workers(context).hold(dataset, count)


@given('the source of the dataset "{dataset:Quoted}" holds no orders')
def step_source_holds_none(context, dataset):
    _workers(context).hold(dataset, 0)


@given('the dataset "{dataset:Quoted}" may not be empty')
def step_may_not_be_empty(context, dataset):
    _workers(context).may_not_be_empty(dataset)


@given('the flow "{flow:Quoted}" sends the dataset "{dataset:Quoted}" to the route "{route:Quoted}"')
def step_sends_to_route(context, flow, dataset, route):
    assert flow == dataset, "the test packages' flows are named by the dataset they send"
    _workers(context).send_to(dataset, route)


@given('the flow "{flow:Quoted}" sends the dataset "{dataset:Quoted}" to the routes "{route:Quoted}" and '
       '"{other:Quoted}"')  # fmt: skip
def step_sends_to_routes(context, flow, dataset, route, other):
    assert flow == dataset, "the test packages' flows are named by the dataset they send"
    _workers(context).send_to(dataset, route, other)


@given("the route \"{route:Quoted}\" looks for the product's database address and secret key")
def step_route_looks_around(context, route):
    _workers(context).switch_route(route, LOOKS_AROUND)


@given('the route "{route:Quoted}" refuses every block, saying "{reason:Quoted}"')
def step_route_refuses(context, route, reason):
    _workers(context).switch_route(route, REFUSES, reason)


@given('a run of the flow "{flow:Quoted}" is waiting')
def step_run_waiting(context, flow):
    _workers(context).queue_run(flow)


@given("no worker is running")
def step_no_worker(context):
    _ok(_workers(context).no_live_worker())


@given('a worker hosts "{package:Quoted}" version "{first:Quoted}" and "{other:Quoted}" version "{second:Quoted}"')
def step_worker_hosts_two_versions(context, package, first, other, second):
    pairs = ((package, first), (other, second))
    for pair in pairs:
        _ok(_workers(context).ensure_in_catalog(*pair))
    _ok(_workers(context).running(*pairs))


@given('a worker hosts the packages "{package:Quoted}" and "{other:Quoted}"')
def step_worker_hosts_two_packages(context, package, other):
    workers = _workers(context)
    workers.short_read_time_limit()  # the scenario's read passes its time limit in seconds, not minutes
    pairs = ((package, DEFAULT_VERSION), (other, DEFAULT_VERSION))
    for pair in pairs:
        _ok(workers.ensure_in_catalog(*pair))
    _ok(workers.running(*pairs))


@given('the read of the dataset "{dataset:Quoted}" hangs')
def step_read_hangs(context, dataset):
    _workers(context).switch(dataset, HANGS)
    _read_waiting(context, dataset)


@given('the read of the dataset "{dataset:Quoted}" crashes its package every time')
def step_read_crashes(context, dataset):
    _workers(context).switch(dataset, CRASHES)
    _read_waiting(context, dataset)


@given('the read of the dataset "{dataset:Quoted}" stores its first record, then stalls, every time')
def step_read_stalls(context, dataset):
    _workers(context).switch(dataset, STALLS)
    _read_waiting(context, dataset)


@given("the read of the dataset \"{dataset:Quoted}\" looks for the product's database address and secret key")
def step_read_looks_around(context, dataset):
    _workers(context).switch(dataset, LOOKS_AROUND)
    _read_waiting(context, dataset)


@given('a worker is part way through a slow read of the dataset "{dataset:Quoted}"')
def step_part_way_through_slow_read(context, dataset):
    workers = _workers(context)
    workers.one_task_at_a_time()  # so "another read" stays waiting while this one runs
    workers.switch(dataset, SLOW)
    _ok(workers.in_catalog(package_of(dataset), DEFAULT_VERSION, records={dataset: SLOW_RECORDS}))
    task_id = workers.queue_read(dataset, DEFAULT_VERSION)
    _ok(workers.running((package_of(dataset), DEFAULT_VERSION)))
    _ok(workers.claimed(task_id))


@given("another read is waiting")
def step_another_read_waiting(context):
    _read_waiting(context, other_dataset(_workers(context).reads[0][0]))


@given("the developer has changed the package's code without recording it")
def step_code_changed(context):
    _workers(context).change_code()


# -- When ------------------------------------------------------------------


@when('the operator starts a worker for the package "{package:Quoted}"')
def step_start_worker(context, package):
    _workers(context).start(package)


@when("the operator looks at the list of workers")
def step_look_at_list(context):
    _workers(context).look_at_list()


@when("the worker runs them")
def step_worker_runs_them(context):
    """The worker is running already: it takes the waiting reads by itself."""


@when("a worker runs the read")
@when("the worker has tried it three times")
def step_a_worker_runs_read(context):
    dataset = _workers(context).reads[-1][0]
    _workers(context).start(package_of(dataset))


@when("the read passes its time limit")
def step_passes_time_limit(context):
    _ok(_workers(context).past_time_limit(_workers(context).last_read()))


@when("the worker has tried it six times")
def step_tried_six_times(context):
    _ok(_workers(context).tried_until_ended(_workers(context).last_read()))


@when("the operator asks the worker to stop")
def step_ask_to_stop(context):
    _workers(context).ask_to_stop()


@when("the worker's process is killed without warning")
def step_kill_worker(context):
    _workers(context).kill()


@when("the operator starts the standard setup on one machine")
def step_start_standard_setup(context):
    context.standard_setup.prepare()
    context.standard_setup.start()
    _workers(context).runner = context.standard_setup.run_fcon


# -- Then ------------------------------------------------------------------


@then('the list of workers shows one worker hosting "{package:Quoted}" version "{version:Quoted}"')
def step_one_worker_hosting(context, package, version):
    _ok(_workers(context).shows_one_worker_hosting(package, version))


@then("it was last heard from within the last half minute")
def step_heard_from(context):
    _ok(_workers(context).heard_from_within(HALF_A_MINUTE_S))


@then("half a minute later the list of workers shows that worker as gone")
def step_shown_gone(context):
    _ok(_workers(context).shown_gone())


@then("the list of workers shows one worker, last heard from moments ago, hosting no package")
def step_one_worker_moments_ago(context):
    _ok(_workers(context).shows_one_heard_from_within(MOMENTS_S))
    _ok(_workers(context).hosts_no_package())


@then('it says no worker hosts "{package:Quoted}" version "{version:Quoted}"')
def step_says_unhosted(context, package, version):
    _ok(_workers(context).says_unhosted(package, version))


@then("the read is still waiting")
@then("the waiting read is still waiting")
def step_read_still_waiting(context):
    _ok(_workers(context).still_waiting(_workers(context).last_read()))


@then("the read ends done, having read {count:d} records")
def step_read_done_count(context, count):
    task_id = _workers(context).last_read()
    _ok(_workers(context).ended_done(task_id))
    read = _workers(context).records_read(task_id)
    assert read == count, "the read's count of records read is %r, not %d" % (read, count)


@then("the {count:d} records are stored, ready to be sealed")
def step_records_stored(context, count):
    stored = _workers(context).stored_records(_workers(context).reads[-1][0])
    assert len(stored) == count, "%d records stored, not %d: %r" % (len(stored), count, stored)


@then("each read ends done, read by the code of its own version")
def step_each_read_own_version(context):
    workers = _workers(context)
    for _dataset, _version, task_id in workers.reads:
        _ok(workers.ended_done(task_id))
    _ok(workers.read_by_own_version())


@then("the read ends done, recording that it found neither")
def step_found_neither(context):
    workers = _workers(context)
    _ok(workers.ended_done(workers.last_read()))
    found = workers.found_in_environment(workers.reads[-1][0])
    assert found == (False, False), "the package's code found (a database address, a secret key): %r" % (found,)


@then('the read of "{dataset:Quoted}" is stopped, to be tried again later')
def step_stopped_for_later(context, dataset):
    _ok(_workers(context).stopped_for_later(_workers(context).last_read(dataset)))


@then('a read of the dataset "{dataset:Quoted}" on the same worker ends done')
def step_other_read_done(context, dataset):
    _ok(_workers(context).ended_done(_read_waiting(context, dataset)))


@then("the read is failed, saying its package crashed three times")
def step_failed_crashing(context):
    workers = _workers(context)
    task_id = workers.last_read()
    _ok(workers.tried_until_ended(task_id))
    _ok(workers.failed_as_crashing(task_id))


@then("the read is failed, saying it is over its time limit and how to give it more time")
def step_failed_over_time(context):
    _ok(_workers(context).failed_over_time(_workers(context).last_read()))


@then("the worker goes on taking other work")
def step_goes_on(context):
    other = other_dataset(_workers(context).reads[0][0])
    _ok(_workers(context).ended_done(_read_waiting(context, other)))


@then("the read it was doing ends done")
def step_read_doing_done(context):
    _ok(_workers(context).ended_done(_workers(context).reads[0][2]))


@then("the worker is no longer listed")
def step_no_longer_listed(context):
    _ok(_workers(context).no_longer_listed())


@then("the run succeeds")
def step_run_succeeds(context):
    _ok(_workers(context).run_succeeded(_workers(context).last_run()))


@then('the run fails, saying the read of "{dataset:Quoted}" returned nothing')
def step_run_fails_empty(context, dataset):
    _ok(_workers(context).run_failed_saying(_workers(context).last_run(), RETURNED_NOTHING, dataset))


@then('the dataset "{dataset:Quoted}" has version {number:d}, with {count:d} records added')
def step_dataset_version(context, dataset, number, count):
    versions = _workers(context).sealed_versions(dataset)
    assert (number, count) in versions, "the sealed versions of %s, (number, added): %r" % (dataset, versions)


@then('the route "{route:Quoted}" received the {count:d} orders')
def step_route_received(context, route, count):
    _ok(_workers(context).received_records(route, count))


@then('the route "{route:Quoted}" received the {count:d} orders, recording that it found neither')
def step_route_received_found_neither(context, route, count):
    workers = _workers(context)
    _ok(workers.received_records(route, count))
    found = workers.found_by_destination(route)
    assert found == (False, False), "the destination's code found (a database address, a secret key): %r" % (found,)


@then('the route "{route:Quoted}" received nothing')
def step_route_received_nothing(context, route):
    _ok(_workers(context).received_nothing(route))


@then('the delivery of version {version:d} to "{route:Quoted}" fails, saying "{reason:Quoted}"')
def step_delivery_fails(context, version, route, reason):
    _ok(_workers(context).delivery_failed_saying(route, version, reason))


@then("it says {count:d} piece of planning waits, and no reading, sealing or delivering")
def step_planning_waits(context, count):
    waiting = _workers(context).waiting_by_kind()
    expected = {kind: 0 for kind in TASK_KINDS} | {PLAN: count}
    assert waiting == expected, "the list's waiting work is %r, not %r: %r" % (
        waiting, expected, _workers(context).listing)  # fmt: skip


@then("the worker does not start")
def step_did_not_start(context):
    _ok(_workers(context).did_not_start())


@then('it says the code of "{package:Quoted}" differs from version "{version:Quoted}" in the catalog, '
      "and to record it first")  # fmt: skip
def step_says_code_differs(context, package, version):
    _ok(_workers(context).says_code_differs(package, version))


# -- newest-version-wins: a read in full asks the source for what it lacked --------------------------------------
# These run on the events project's shop system and warehouse (pages/events_project.py), as a worker of the scenario's
# engine reads it (pages/scenario_engine.py): a run of the orders' flow reads the shop's orders in full.

FIRST_ORDER = 1001
WITHIN_A_RUN_S = 60  # a run's read, seal and delivery
TOWARDS_BUDGET = "minute"


def _shop(context):
    return context.events_project


def _read_in_full(context, kind):
    """The orders read in full as `kind` says, sent to the warehouse; their flow switched on."""
    _shop(context).declare(orders_kind=kind)
    _shop(context).record_declared()
    context.scenario_engine.switch_on(dp.ORDERS_FLOW)


def _held(context, order_ids):
    """The shop's system holds those orders, and a run of the orders has delivered them to the warehouse."""
    context.orders_held = list(order_ids)
    _shop(context).shop_holds_orders(order_ids)
    run_id = context.scenario_engine.queue_run(dp.ORDERS_FLOW)
    _ok(context.scenario_engine.run_succeeded(run_id))
    _ok(_shop(context).holds_keys_within(order_ids, WITHIN_A_RUN_S + len(context.orders_held) // 10))


def _asked_since(context):
    """How many more times the shop's system was asked for each order since the run began, by its number as text."""
    now, before = _shop(context).all_asks(), context.asks_before
    return {key: count - before.get(key, 0) for key, count in now.items() if count > before.get(key, 0)}


@given('a dataset of orders read in full, whose source can fetch an order by its key, delivered to the route '
       '"{route:Quoted}"')  # fmt: skip
def step_read_in_full_fetching(context, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %s" % dp.WAREHOUSE
    _read_in_full(context, ep.READ_FETCHING)


@given('a dataset of orders read in full, whose source can fetch 1 order a call, delivered to the route "{route:Quoted}"')
def step_read_in_full_one_a_call(context, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %s" % dp.WAREHOUSE
    _read_in_full(context, ep.READ_FETCHING)
    context.scenario_engine.set_dataset(dp.ORDERS, "fetch batch size", "1")


@given("a dataset of orders read in full, whose source can't fetch an order by its key, delivered to the route "
       '"{route:Quoted}"')  # fmt: skip
def step_read_in_full_listing(context, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %s" % dp.WAREHOUSE
    _read_in_full(context, ep.READ_LISTING)


@given("a dataset of orders read in full, whose source fetches all the orders it is asked for in one call, within a "
       "budget of {calls:d} calls a minute")  # fmt: skip
def step_read_in_full_budgeted(context, calls):
    _read_in_full(context, ep.READ_BUDGETED)
    context.budgets.set(ep.BUDGET, {TOWARDS_BUDGET: calls})


@given("the warehouse holds orders {first:d}, {second:d} and {third:d}")
def step_warehouse_holds_three(context, first, second, third):
    _held(context, [first, second, third])


@given("the warehouse holds {count:d} orders")
def step_warehouse_holds_count(context, count):
    _held(context, range(FIRST_ORDER, FIRST_ORDER + count))


@given("the warehouse holds 1,000 orders, of which the source no longer has {gone:d}")
def step_warehouse_holds_thousand(context, gone):
    _held(context, range(FIRST_ORDER, FIRST_ORDER + 1000))
    context.orders_gone = context.orders_held[-gone:]
    _shop(context).shop_forgets_orders(context.orders_gone)


@given("the source no longer has order {order_id:d}")
def step_source_lacks(context, order_id):
    _shop(context).shop_forgets(order_id)


@given("the source's list leaves out order {order_id:d}, which it still has")
def step_list_leaves_out_one(context, order_id):
    _shop(context).list_leaves_out([order_id])


@given("the source's list leaves out {count:d} of them, which it still has")
def step_list_leaves_out_many(context, count):
    _shop(context).list_leaves_out(context.orders_held[-count:])


@given("the source's list leaves out orders {first:d} and {second:d}, fails when asked for order {failing:d}, and no "
       "longer has order {gone:d}")  # fmt: skip
def step_list_leaves_out_fails(context, first, second, failing, gone):
    _shop(context).list_leaves_out([first, second])
    _shop(context).shop_fails_on(failing)
    _shop(context).shop_forgets(gone)
    context.waits_skipped = True  # the source fails try after try: time passes between the run's tries


@when("a run of the orders ends")
def step_run_of_orders_ends(context):
    context.asks_before = _shop(context).all_asks()
    context.orders_run = context.scenario_engine.queue_run(dp.ORDERS_FLOW)
    if getattr(context, "waits_skipped", False):
        _workers(context).run_ended_waits_skipped(context.orders_run)
    else:
        _workers(context).run_ended(context.orders_run)
    _ok(context.scenario_engine.deliveries_settled(_shop(context).full_name(dp.WAREHOUSE), WITHIN_A_RUN_S))


@then("the source was asked for order {order_id:d} by its key")
def step_source_asked(context, order_id):
    asked = _asked_since(context)
    assert asked.get(str(order_id)), "the source was asked for %r since the run began, not order %d" % (asked, order_id)


@then("the source was asked for {count:d} orders by their keys")
def step_source_asked_count(context, count):
    asked = _asked_since(context)
    assert len(asked) == count, "the source was asked for %d orders by their keys, not %d" % (len(asked), count)


@then("each of the {count:d} orders was asked for once")
def step_each_asked_once(context, count):
    asked = _asked_since(context)
    gone = [str(order_id) for order_id in context.orders_gone]
    not_once = {key: asked.get(key, 0) for key in gone if asked.get(key, 0) != 1}
    assert len(gone) == count and not not_once, "orders asked for other than once: %r" % dict(list(not_once.items())[:20])


@then("within {seconds:d} seconds the warehouse holds orders {first:d} and {second:d} only")
def step_holds_only(context, seconds, first, second):
    _ok(_shop(context).holds_only_within([first, second], seconds))


@then("the warehouse still holds orders {first:d}, {second:d} and {third:d}")
def step_still_holds_three(context, first, second, third):
    held = set(_shop(context).keys_held())
    assert held == {str(first), str(second), str(third)}, "the warehouse holds %r" % sorted(held)


@then("the warehouse still holds {count:d} orders")
def step_still_holds_count(context, count):
    held = set(_shop(context).keys_held())
    assert len(held) == count, "the warehouse holds %d orders" % len(held)


@then("within {seconds:d} seconds the warehouse holds {count:d} orders")
def step_holds_count_within(context, seconds, count):
    _ok(_shop(context).holds_count_within(count, seconds))


@then("the run fails, saying the source's list is incomplete and to look at the source before the next run")
def step_run_fails_incomplete(context):
    _ok(_workers(context).run_failed_saying(context.orders_run, *ep.LIST_INCOMPLETE))


@then("the read's log says 1 record was missing and could not be checked")
def step_log_unchecked(context):
    _ok(context.scenario_engine.run_log_says(context.orders_run, *ep.MISSING_UNCHECKED))


@then("the read's log says 1 record was missing and not deleted, as the source can't fetch by key")
def step_log_not_deleted(context):
    _ok(context.scenario_engine.run_log_says(context.orders_run, *ep.MISSING_NOT_DELETED))


# -- newest-version-wins: a killed developer's read --------------------------------------------------------------

KILLED_FILE = (1001, 1002, 1003)  # the orders of the file the killed read was reading
KILLED_AFTER = 2  # how many of them it had stored
KILLED_SHOP, KILLED_DAY = 12, "18 Oct 2026"


@given("a dataset of orders that no flow reads")
def step_dataset_no_flow(context):
    context.data_commands.give_dataset()


@given("a developer's read of a file into the orders was killed part way, more than five minutes ago")
def step_killed_read(context):
    context.data_commands.leave_killed_read(KILLED_FILE, KILLED_SHOP, day_of(KILLED_DAY), KILLED_AFTER)


@when("the developer reads the file into the orders again")
def step_read_again(context):
    context.data_commands.read_file_again()


@then("the read succeeds")
def step_read_succeeds(context):
    _ok(context.data_commands.read_succeeded())


@then("nothing of the killed read is kept")
def step_nothing_of_killed(context):
    _ok(context.data_commands.nothing_kept_of_killed())
