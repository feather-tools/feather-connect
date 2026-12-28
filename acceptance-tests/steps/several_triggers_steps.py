"""Steps of the several-triggers capability (issue #207): one dataset of the shop's orders fed by a poll, the
shop's webhook and a full comparison on a schedule of its own, read once whatever its slices, and a record that
moves to another slice arriving newest last.

The orders are the events project's (pages/events_project.py): polled by their change time from the fake shop
system, which also fetches an order by its key and lists every order; the webhook is pages/shop_webhook.py,
the engine pages/scenario_engine.py, the dataset's page and its table "Triggers" pages/data_pages.py, the
check of a flow pages/project_commands.py. What the warehouse holds at the end, and "the comparison still runs
to its end", are events_and_readiness_steps.py's.

A poll the scenario says runs is a run of the orders' flow queued by hand, as the scheduler queues one; a poll
"every minute" is the scheduler's own. The night's comparison is queued by hand too, marked as a comparison.
The comparison's schedule is set, cleared and switched off on the dataset's Settings page, as an operator does.
"No full comparison starts" is checked over a window in which one is due: the scenario leaves a start of the
comparison missed 30 hours back, so last night's 2 o'clock is due at once and the scheduler would catch up with
it at its next tick, were the comparison on.

Waits for what the scheduler starts allow its tick and the run's own work on top of the schedule (MARGIN_S).

Every quoted value is a Name: text with no quote in it."""

from behave import given, then, when

from pages import delivery_project as dp
from pages import event_commands as ec
from pages import events_project as ep
from pages import project_commands as pc
from pages.data_pages import COMPARISON_SCHEDULE, NO_SCHEDULE

WITHIN_A_ROUTE_S = 90  # a seal, then a worker's delivery
FIRST_START_S = 150  # a worker's first start syncs uv's environment, then the run
MINUTE_S, TWO_MINUTES_S = 60, 120
MARGIN_S = 60  # past a scheduled start: the scheduler's tick (5 s), a worker's claim, the read, seal and delivery
SCHEDULED_POLL_S = FIRST_START_S + MINUTE_S + MARGIN_S  # the next poll every minute, on a worker starting now
MISSED_HOURS = 30  # a comparison missed this long ago: a night's 2 o'clock lies between, whatever the time now
NO_COMPARISON_FOR_S = 30  # six ticks of the scheduler, each of which would catch up with the missed comparison
SHOP_FIELD, BUCKET_FIELD = "shop", "bucket"  # the slices' fields: a split by shop, a spread by the key's hash
LISTED_ORDERS = range(1001, 1009)  # the orders the shop lists when a scenario names none


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _project(context):
    return context.events_project


def _engine(context):
    return context.scenario_engine


def _warehouse(route):
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)


def _orders_given(context, kind):
    """The project, its orders coming as `kind` says, recorded; their flow switched on; a webhook's secret set."""
    _project(context).declare(orders_kind=kind)
    _project(context).record_declared()
    _engine(context).switch_on(dp.ORDERS_FLOW)
    if kind in (ep.POLLED_PUSHED, ep.POLLED_PUSHED_COMPARED):
        context.shop_webhook.operator_sets_secret()


def _poll(context):
    """A poll of the orders, queued as the scheduler queues one, run to its end."""
    _ok(_engine(context).run_succeeded(_engine(context).queue_run(dp.ORDERS_FLOW)))


def _signed_in(context):
    """The data pages, the user signed in to the scenario's server as an operator."""
    _engine(context).server_running()
    if context.data_pages.who not in context.world.pages:
        context.dashboard.sign_in_operator()
    return context.data_pages


def _dataset_page(context):
    """The dataset's page, opened by the user signed in to the scenario's server."""
    _signed_in(context).open_dataset(_project(context).orders_dataset)
    return context.data_pages


def _while_run(context, run_id, problem):
    """The problem, with how the run stands when there is one: a run that failed says why."""
    return None if problem is None else "%s; %s" % (problem, context.workers.run_shown(run_id))


def _sealed_keys(records):
    return sorted(str(record["order_id"]) for record in records)


# -- the datasets ------------------------------------------------------------------------------------------


@given("a dataset of orders polled from the shop every minute, which also takes the shop's webhook and is compared "
       'in full every night, delivered to the route "{route:Name}"')  # fmt: skip
def step_polled_pushed_compared(context, route):
    _warehouse(route)
    _orders_given(context, ep.POLLED_PUSHED_COMPARED)


@given('a dataset of orders polled from the shop, which also takes the shop\'s webhook, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_polled_pushed(context, route):
    _warehouse(route)
    _orders_given(context, ep.POLLED_PUSHED)


@given('a dataset of orders polled from the shop every minute, and compared in full every night, delivered to the '
       'route "{route:Name}"')  # fmt: skip
def step_polled_compared(context, route):
    _warehouse(route)
    _orders_given(context, ep.POLLED_COMPARED)


@given("a dataset of orders polled from the shop, compared in full every night at 2 o'clock as the code says")
def step_polled_compared_at_two(context):
    _orders_given(context, ep.POLLED_COMPARED)


@given("a dataset of orders polled from the shop, split by the shop the order belongs to")
def step_polled_by_shop(context):
    _orders_given(context, ep.POLLED_BY_SHOP)


@given('a dataset of orders polled from the shop, split by the shop the order belongs to, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_polled_by_shop_to(context, route):
    _warehouse(route)
    _orders_given(context, ep.POLLED_BY_SHOP)


@given("a dataset of orders pushed by the shop as events, which the shop can list in full, spread over four slices "
       "by their keys")  # fmt: skip
def step_pushed_spread(context):
    _orders_given(context, ep.LISTED_SPREAD)
    _project(context).shop_holds_orders(list(LISTED_ORDERS))


# -- the dataset's page --------------------------------------------------------------------------------------


@when("the user opens the dataset's page")
def step_open_dataset_page(context):
    _dataset_page(context)


@then("the page shows its three triggers: the poll every minute, the webhook, and the full comparison every night")
def step_shows_three_triggers(context):
    page = context.data_pages
    _ok(page.shows_poll_problem(ep.EVERY_MINUTE))
    _ok(page.shows_webhook_problem())
    _ok(page.shows_comparison_problem(ep.NIGHTLY))


# -- the check ------------------------------------------------------------------------------------------------


@given("a flow whose orders are polled and compared in full every night, from a shop that can't list every order")
def step_flow_compared_without_list(context):
    context.project_commands.started_flow("shop-flows", "orders-sync")
    context.project_commands.orders_polled_compared_without_list()


@when("the developer checks the flow")
def step_check_flow(context):
    context.project_commands.fcon("check")


@then("the check refuses the full comparison, saying the source needs to list every record")
def step_check_refuses_comparison(context):
    _ok(context.project_commands.exited(pc.FAILING))
    _ok(context.project_commands.says_words(*pc.COMPARISON_NEEDS_LIST))


# -- the shop's system and its webhook ---------------------------------------------------------------------


@given('the shop\'s system changes order {order_id:d} to "{status:Name}"')
@when('the shop\'s system changes order {order_id:d} to "{status:Name}"')
def step_shop_changes(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    context.shop_status = status


@given('the shop\'s system has order {order_id:d} as "{status:Name}"')
def step_shop_has(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)


@given("the shop's system has order {first:d} of shop {first_shop:d} and order {second:d} of shop {second_shop:d}")
def step_shop_has_two_shops(context, first, first_shop, second, second_shop):
    _project(context).shop_holds(first, shop=first_shop, status="paid")
    _project(context).shop_holds(second, shop=second_shop, status="paid")


@when("the shop's webhook names order {order_id:d}, and then the next poll runs")
def step_webhook_then_poll(context, order_id):
    context.shop_webhook.send([ec.trigger_event(order_id)])
    _ok(context.shop_webhook.said_taken(1))
    # The webhook's version first: the warehouse holds it before the poll starts.
    _ok(_project(context).holds_within(order_id, context.shop_status, FIRST_START_S))
    _poll(context)


@when('the shop\'s webhook arrives late, with order {order_id:d} as "{status:Name}"')
def step_late_webhook(context, order_id, status):
    context.shop_webhook.send([ec.full_event(order_id, status)])
    _ok(context.shop_webhook.said_taken(1))


@then('the dataset holds one new version of order {order_id:d}, status "{status:Name}"')
def step_one_new_version(context, order_id, status):
    records = [each for each in _engine(context).sealed_records(dp.ORDERS) if str(each["order_id"]) == str(order_id)]
    statuses = [each.get(ep.STATUS_FIELD) for each in records]
    assert statuses == [status], "the dataset's sealed versions hold order %d as %r" % (order_id, statuses)


@then('the warehouse got order {order_id:d} "{status:Name}" once')
def step_got_once(context, order_id, status):
    _ok(_engine(context).deliveries_settled(_project(context).full_name(dp.WAREHOUSE), WITHIN_A_ROUTE_S))
    sent = _project(context).statuses_sent(order_id)
    assert sent == [status], "the warehouse was sent order %d as %r, in that order" % (order_id, sent)


# -- polls while the comparison reads ------------------------------------------------------------------------


@given("the night's full comparison is still reading")
def step_comparison_reading(context):
    _project(context).shop_holds(1000, status="paid")  # so the comparison keeps a record: it is not empty
    _project(context).hold_list()
    context.comparison_run = _engine(context).queue_comparison(dp.ORDERS_FLOW)
    _ok(_while_run(context, context.comparison_run, _project(context).list_given_within(FIRST_START_S)))


@then('within two minutes the warehouse holds order {order_id:d}, status "{status:Name}"')
def step_holds_within_two_minutes(context, order_id, status):
    # The next poll every minute reads it; the margin is the scheduler's tick and the worker's work after it.
    _ok(_project(context).holds_within(order_id, status, TWO_MINUTES_S + MARGIN_S))


# -- the comparison's schedule ---------------------------------------------------------------------------------


@when("the user sets the dataset's full comparison schedule to 3 o'clock every night")
def step_set_comparison_at_three(context):
    _signed_in(context).change_setting(_project(context).orders_dataset, COMPARISON_SCHEDULE, ep.NIGHTLY_AT_3)


@then("the dataset's page shows the full comparison every night at 3 o'clock, set by an operator")
def step_page_shows_at_three(context):
    _ok(_dataset_page(context).shows_comparison_problem(ep.NIGHTLY_AT_3, by_operator=True))


@then("when the user clears it, the page shows it every night at 2 o'clock, from the code")
def step_cleared_shows_at_two(context):
    _signed_in(context).use_the_codes(_project(context).orders_dataset, COMPARISON_SCHEDULE)
    _ok(_dataset_page(context).shows_comparison_problem(ep.NIGHTLY))


@when("the user switches the dataset's full comparison off")
def step_switch_comparison_off(context):
    page = _signed_in(context)
    context.switched_off_at = _engine(context).now()
    page.change_setting(_project(context).orders_dataset, COMPARISON_SCHEDULE, NO_SCHEDULE)


@then("the dataset's page shows the full comparison as off")
def step_page_shows_off(context):
    _ok(_dataset_page(context).shows_comparison_off_problem())


@then("no full comparison starts, while the polls go on")
def step_no_comparison_polls_go_on(context):
    engine, flow = _engine(context), _project(context).flow_name(dp.ORDERS_FLOW)
    engine.running()
    # Last night's 2 o'clock made due: switched on, the comparison would start at the scheduler's next tick.
    seeded = engine.missed_comparison(dp.ORDERS_FLOW, MISSED_HOURS)
    _ok(engine.no_comparison_problem(flow, context.switched_off_at, seeded, NO_COMPARISON_FOR_S))
    _ok(engine.scheduled_poll_since(flow, context.switched_off_at, SCHEDULED_POLL_S))
    _ok(engine.no_comparison_problem(flow, context.switched_off_at, seeded, 0))


# -- read once, whatever the slices ---------------------------------------------------------------------------


@when("the poll runs")
def step_poll_runs(context):
    _poll(context)


@when("its full comparison runs")
def step_its_comparison_runs(context):
    # A pushed dataset's comparison is a run of its flow, queued by hand as its schedule would queue it.
    _ok(_engine(context).run_succeeded(_engine(context).queue_run(dp.ORDERS_FLOW)))


@then("the shop's system was asked for the orders once")
def step_asked_for_orders_once(context):
    reads = _project(context).calls_of(ep.READ_CALL)
    assert reads == 1, "the shop's system was asked for the orders %d times" % reads


@then("the shop's system was asked for the list of orders once")
def step_asked_for_list_once(context):
    lists = _project(context).calls_of(ep.LIST_CALL)
    assert lists == 1, "the shop's system was asked for the list of orders %d times" % lists


@then("the slice of shop {first_shop:d} holds order {first:d}, and the slice of shop {second_shop:d} holds order "
      "{second:d}")  # fmt: skip
def step_slices_hold(context, first_shop, first, second_shop, second):
    slices = _engine(context).sealed_by_slice(dp.ORDERS, SHOP_FIELD)
    held = {shop: _sealed_keys(records) for shop, records in slices.items()}
    wanted = {str(first_shop): [str(first)], str(second_shop): [str(second)]}
    found = {shop: held.get(shop) for shop in wanted}
    assert found == wanted, "the slices by shop hold %r" % held


@then("each order is held in its slice")
def step_each_in_its_slice(context):
    slices = _engine(context).sealed_by_slice(dp.ORDERS, BUCKET_FIELD)
    held = {str(bucket): _sealed_keys(records) for bucket, records in slices.items() if records}
    wanted = {}
    for order_id in LISTED_ORDERS:
        wanted.setdefault(str(ep.bucket_of(order_id)), []).append(str(order_id))
    assert held == {bucket: sorted(keys) for bucket, keys in wanted.items()}, (
        "expected each order once, in the bucket of its key %r; the slices by bucket hold %r" % (wanted, held))


# -- a record that moves to another slice ------------------------------------------------------------------------


@given('order {order_id:d} of shop {shop:d}, status "{status:Name}", is still being sent to the warehouse, which is '
       "slow to answer")  # fmt: skip
def step_being_sent_slowly(context, order_id, shop, status):
    project = _project(context)
    context.slow_version = (shop, status)
    project.slow_once(order_id)
    project.shop_holds(order_id, shop=shop, status=status)
    run_id = _engine(context).queue_run(dp.ORDERS_FLOW)
    _ok(_while_run(context, run_id, project.slow_write_begun_within(order_id, FIRST_START_S)))


@when('order {order_id:d} moves to shop {shop:d}, status "{status:Name}", and the poll runs')
def step_moves_and_poll(context, order_id, shop, status):
    _project(context).shop_holds(order_id, shop=shop, status=status)
    _poll(context)


@then('the warehouse ends holding order {order_id:d} of shop {shop:d}, status "{status:Name}"')
def step_ends_holding(context, order_id, shop, status):
    project, route = _project(context), _project(context).full_name(dp.WAREHOUSE)
    old_shop, old_status = context.slow_version
    # While the old slice's version is still being sent, the new slice's delivery waits behind it, as its page
    # says, and the warehouse has not been sent the newer version.
    _signed_in(context)
    _ok(context.route_page.waits_behind_problem(route, ep.SHOP_SLICE % shop, 1, ep.SHOP_SLICE % old_shop,
                                                WITHIN_A_ROUTE_S))  # fmt: skip
    sent = project.statuses_sent(order_id)
    assert sent == [], "the warehouse was sent order %d as %r while its old version was still being sent" % (
        order_id, sent)  # fmt: skip
    project.let_slow_write_go(order_id)
    _ok(_engine(context).deliveries_settled(route, WITHIN_A_ROUTE_S))
    _ok(project.holds_within(order_id, status, WITHIN_A_ROUTE_S))
    sent = project.statuses_sent(order_id)
    assert sent == [old_status, status], "the warehouse was sent order %d as %r, in that order" % (order_id, sent)
    shops = [posting.record.get(SHOP_FIELD) for posting in project.postings_of(order_id)]
    assert shops == [shop], "the warehouse holds order %d of the shops %r" % (order_id, shops)
