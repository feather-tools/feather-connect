"""Steps of the events-and-readiness capability: the shop's orders pushed as
events with `fcon data push` and delivered to the test warehouse by a worker,
and the flows "daily-report" and "hourly-report" waiting for their data, seen
and closed with `fcon readiness` (pages/events_project.py,
pages/event_commands.py, pages/scenario_engine.py, pages/readiness.py). The
reads of orders reuse the stored-data page object (pages/data_commands.py).

The newest-version-wins change adds a comparison of the orders running beside
their events (its list held once read and let go), the shop asked for an order
again, a project checked for a comparison without a fetch, and events that say
an order was deleted.

The webhooks change adds a shop that closes the day (`Block(closed_through=...)`,
read by a worker) and the scheduled full comparison of pushed orders the shop
can list (`list_all()`); the webhook itself is in webhooks_steps.py.

Every quoted value is a Name: text with no quote in it."""

from datetime import UTC, datetime, timedelta

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp
from pages import event_commands as ec
from pages import events_project as ep
from pages import project_commands as pc
from pages import readiness as rd
from pages.data_commands import CHANGED_AMOUNT, day_of

# Orders the scenarios read when the words name none: three of shop 12 (later days: the next numbers).
SHOP = 12
ORDERS_OF_A_DAY = (1001, 1002, 1003)
BURST = 1000
BURST_FIRST = 2001  # the burst's orders, numbered from here
EVENT_HOUR_MINUTES = 30  # an event sent "during an hour" happened in its middle
WITHIN_A_ROUTE_S = 60  # a seal, then a worker's delivery
SHOP_BACK_WITHIN_S = 150  # a failed fetch is tried again after 30 s, then 60 s


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{1,2} [A-Z][a-z]{2} \d{4}")
def _day(text):
    """A day as a scenario writes it: '18 Oct 2026'."""
    return day_of(text)


@parse.with_pattern(r"late data|readiness interval")
def _setting(text):
    """A dataset's setting the operator sets, as the words name it."""
    return text


register_type(Name=_name, Day=_day, ReadinessSetting=_setting)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _warehouse(route):
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)


def _project(context):
    return context.events_project


def _engine(context):
    return context.scenario_engine


def _push(context, *events):
    """The engine running, then the events pushed as one file."""
    _engine(context).running()
    return context.event_commands.pushed_well(list(events))


def _orders_given(context, kind):
    """The project, its orders coming as `kind` says, recorded; their flow switched on."""
    _project(context).declare(orders_kind=kind)
    _project(context).record_declared()
    _engine(context).switch_on(dp.ORDERS_FLOW)
    context.data_commands.use_dataset(_project(context).orders_dataset)


def _report_given(context, report, orders_kind=ep.FROM_FILE, lines=False):
    """The project with the report that waits, recorded; its flows switched on, its datasets' interval short."""
    _project(context).declare(orders_kind=orders_kind, lines=lines, report=report)
    _project(context).record_declared()
    waited = [dp.ORDERS, ep.ORDER_LINES] if lines else [dp.ORDERS]
    _engine(context).short_interval(*waited)
    _engine(context).switch_on(dp.ORDERS_FLOW, *([ep.LINES_FLOW] if lines else []), report.name)
    context.data_commands.use_dataset(_project(context).orders_dataset)


def _read_orders_of(context, day, shop=SHOP, ids=ORDERS_OF_A_DAY):
    context.data_commands.read_orders(list(ids), shop, day, setup=True)


def _read_lines_of(context, day, shop=SHOP):
    """One order line for each order of the day, into the order lines split by shop and by day."""
    lines = [{ep.LINE_KEY: number, "order_id": order_id, "shop": shop, "ordered_at": "%sT09:00:00Z" % day.isoformat()}
             for number, order_id in enumerate(ORDERS_OF_A_DAY, start=1)]  # fmt: skip
    context.data_commands.read_split(_project(context).lines_dataset_by_day, ep.LINE_KEY, lines, setup=True)


# -- events: the project and the shop --------------------------------------------------


@given('a dataset of orders pushed by the shop as events, delivered to the route "{route:Name}"')
def step_orders_pushed(context, route):
    _warehouse(route)
    _orders_given(context, ep.FULL_EVENTS)


@given('a dataset of orders whose events only name the order, delivered to the route "{route:Name}"')
def step_orders_triggered(context, route):
    _warehouse(route)
    _orders_given(context, ep.TRIGGER_EVENTS)


@given("a read of the shop's products is still running")
def step_products_read_running(context):
    _project(context).declare(products=True)
    _project(context).record_declared()
    run_id = _engine(context).queue_run(ep.PRODUCTS_FLOW)
    context.products_read = _engine(context).read_claimed(run_id)


@given('a dataset of orders pushed by the shop as events, which the shop can list in full, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_orders_listed(context, route):
    _warehouse(route)
    _orders_given(context, ep.LISTED)


@given("the shop's system holds order {order_id:d}, status \"{status:Name}\"")
def step_shop_holds(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)


@given("the shop's system holds order {order_id:d}, status \"{status:Name}\", whose event was lost")
def step_shop_holds_lost(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)  # and no event of it is pushed


@given("the warehouse holds order {order_id:d}, which the shop's system no longer has")
def step_warehouse_holds_forgotten(context, order_id):
    _project(context).shop_holds(order_id, status="paid")
    whole = _project(context).sends_whole_records()
    _push(context, ec.full_event(order_id, "paid") if whole else ec.trigger_event(order_id))
    _ok(_project(context).holds_within(order_id, "paid", WITHIN_A_ROUTE_S))
    _project(context).shop_forgets(order_id)


@given("the shop's system is down")
def step_shop_down(context):
    _project(context).shop_down()


@given("the shop's system refuses order {order_id:d} for good")
def step_shop_refuses(context, order_id):
    _project(context).shop_refuses(order_id)


@given("the operator has set the fetch tries of orders to {count:d}")
def step_fetch_tries(context, count):
    _engine(context).set_dataset(dp.ORDERS, "fetch tries", str(count))


@given("the operator has set the retry time of orders to {seconds:d} seconds")
def step_retry_time(context, seconds):
    _engine(context).set_dataset(dp.ORDERS, "retry time", "%ds" % seconds)


@given('the operator has set the {setting:ReadinessSetting} of orders to "{value:Name}"')
def step_orders_setting(context, setting, value):
    _engine(context).set_dataset(dp.ORDERS, setting, value)


# -- events: the shop sends ------------------------------------------------------------


@when('the shop sends the event "{event_id:Name}" with order {order_id:d}, status "{status:Name}"')
def step_sends_event(context, event_id, order_id, status):
    _push(context, ec.full_event(order_id, status, event_id))


@when('the shop sends the event "{event_id:Name}" with order {order_id:d}, status "{status:Name}", twice')
def step_sends_event_twice(context, event_id, order_id, status):
    _push(context, ec.full_event(order_id, status, event_id))
    _push(context, ec.full_event(order_id, status, event_id))


@when('the shop sends order {order_id:d}, status "{first:Name}", numbered {first_number:d}, and then order '
      '{again:d}, status "{second:Name}", numbered {second_number:d}')  # fmt: skip
def step_sends_out_of_order(context, order_id, first, first_number, again, second, second_number):
    # One push: the hub orders a record's events by the source's numbers among those it seals together.
    _push(context, ec.full_event(order_id, first, sequence=first_number),
          ec.full_event(again, second, sequence=second_number))  # fmt: skip


PRICE_DAY = (2026, 10, 18)  # the day the shop's priced events happened on, in UTC


def _priced(order_id, price, at):
    """A full event of the order with that price, happened at `at` ("10:05") on PRICE_DAY."""
    hours, minutes = (int(part) for part in at.split(":"))
    happened = datetime(*PRICE_DAY, hours, minutes, tzinfo=UTC)
    return {"id": ec.new_event_id(), "record": {"order_id": order_id, "price": price}, "time": happened.isoformat()}


def _prices_held(context, order_id):
    return [posting.record.get("price") for posting in _project(context).postings_of(order_id)]


@given("the shop sent order {order_id:d} with the price {price} at {at}, and it reached the warehouse")
def step_priced_sent(context, order_id, price, at):
    _push(context, _priced(order_id, price, at))
    _ok(_project(context)._until(lambda: _prices_held(context, order_id) == [price], WITHIN_A_ROUTE_S,  # noqa: SLF001
                                 "order %s at the price %s" % (order_id, price), dp.WAREHOUSE))  # fmt: skip


@when("the shop sends order {order_id:d} with the price {price} at {at} again")
def step_priced_again(context, order_id, price, at):
    event = _priced(order_id, price, at)
    _push(context, event)
    _ok(context.event_commands.event_done_within(event["id"], WITHIN_A_ROUTE_S))


@then("the warehouse still holds order {order_id:d} with the price {price}")
def step_price_still_held(context, order_id, price):
    held = _prices_held(context, order_id)
    assert held == [price], "the warehouse holds order %s at the prices %r" % (order_id, held)


@when("the shop sends ten events naming order {order_id:d} at once")
def step_sends_ten_triggers(context, order_id):
    _push(context, *(ec.trigger_event(order_id) for _ in range(10)))


@when('the shop sends order {order_id:d} whole, status "{status:Name}"')
def step_sends_whole_to_a_fetching_dataset(context, order_id, status):
    _push(context, ec.full_event(order_id, status))


@when("the shop sends an event naming order {order_id:d}")
def step_sends_trigger(context, order_id):
    _push(context, ec.trigger_event(order_id))


@when("the shop sends 1,000 events, one for each of 1,000 orders, in one burst")
def step_sends_burst(context):
    _push(context, *(ec.full_event(BURST_FIRST + number, "paid") for number in range(BURST)))


# -- events: what was kept and delivered -------------------------------------------------


@then('the event "{event_id:Name}" is kept at once')
def step_event_kept(context, event_id):
    _ok(context.event_commands.said_taken(1, repeated=0))
    states = context.event_commands.event_states(event_id)
    assert len(states) == 1, "the inbox holds %r of the event %s" % (states, event_id)


@then('within {seconds:d} seconds the warehouse holds order {order_id:d}, status "{status:Name}"')
def step_holds_within(context, seconds, order_id, status):
    _ok(_project(context).holds_within(order_id, status, seconds))


@then('within {seconds:d} seconds the warehouse holds order {order_id:d}, status "{status:Name}", written once')
def step_holds_written_once(context, seconds, order_id, status):
    _ok(_project(context).holds_within(order_id, status, seconds))
    written = _project(context).written_more_than_once([order_id])
    assert not written, "the warehouse wrote %r times" % written


@then('the inbox counts {count:d} repeat of the event "{event_id:Name}"')
def step_repeats(context, count, event_id):
    repeats = context.event_commands.repeats(event_id)
    assert repeats == count, "the inbox counts %r repeats of %s" % (repeats, event_id)


@then("the shop's system was asked for order {order_id:d} once")
def step_asked_once(context, order_id):
    asked = _project(context).asks_for(order_id)
    assert asked == 1, "the shop's system was asked for order %d %d times" % (order_id, asked)


@then("within {seconds:d} seconds order {order_id:d} is deleted at the warehouse")
def step_deleted_within(context, seconds, order_id):
    _ok(_project(context).deleted_within(order_id, seconds))


@then("the inbox shows {count:d} event of orders waiting")
def step_inbox_waiting(context, count):
    pushed = context.event_commands.pushed[-1]
    _ok(_project(context).asked_within(pushed.get("key"), WITHIN_A_ROUTE_S))  # its fetch was tried, and failed
    waiting = context.event_commands.waiting()
    assert waiting == count, "the inbox holds %d events of the orders waiting" % waiting


@then("the inbox shows no event of orders waiting")
def step_inbox_empty(context):
    _ok(context.event_commands.comes_to_wait(0, WITHIN_A_ROUTE_S))
    _ok(context.shop_webhook.nothing_kept_of_refused())  # and none of a request the webhook refused was kept


@then('once the shop\'s system is back, holding order {order_id:d}, status "{status:Name}", the warehouse holds order '
      '{again:d}, status "{held:Name}"')  # fmt: skip
def step_shop_back(context, order_id, status, again, held):
    _project(context).shop_holds(order_id, status=status)
    _project(context).shop_back()
    _ok(_project(context).holds_within(again, held, SHOP_BACK_WITHIN_S))


@then("within {seconds:d} seconds order {order_id:d} is set aside, saying the fetch failed")
def step_set_aside_fetch_failed(context, seconds, order_id):
    _ok(context.event_commands.set_aside_within(order_id, dp.WAREHOUSE, seconds))


@then("within 5 minutes the warehouse holds the 1,000 orders, each written once")
def step_burst_held(context):
    keys = [BURST_FIRST + number for number in range(BURST)]
    _ok(_project(context).holds_keys_within(keys, 5 * 60))
    written = _project(context).written_more_than_once(keys)
    assert not written, "orders written other than once: %r" % dict(list(written.items())[:20])


@then("the read of the shop's products is still running")
def step_products_still_running(context):
    state = _engine(context).task_state(context.products_read)
    assert state == "claimed", "the read of the products is %s" % state


@when("the orders' scheduled comparison runs")
def step_scheduled_comparison(context):
    # Queued by hand, as the scheduler queues it: the flow's schedule never comes round in a scenario.
    context.comparison_run = _engine(context).queue_run(dp.ORDERS_FLOW)


# -- what runs first in a flow ----------------------------------------------------------------


@given('a full comparison of the orders is waiting, and after it came the event of order {order_id:d}, status '
       '"{status:Name}"')  # fmt: skip
def step_comparison_waits_then_event(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    context.comparison_run = _engine(context).queue_before_the_worker(dp.ORDERS_FLOW)
    context.event_commands.pushed_well([ec.full_event(order_id, status)])
    _engine(context).pushed_events_are_due()


@when("a worker that runs one piece of work at a time starts")
def step_one_at_a_time_worker(context):
    context.workers.one_task_at_a_time()
    _engine(context).running()


@then("order {order_id:d} reaches the warehouse before the comparison reads any order")
def step_event_first(context, order_id):
    _ok(_project(context).holds_keys_within([order_id], WITHIN_A_ROUTE_S))
    _ok(_engine(context).run_succeeded(context.comparison_run))  # so its first read has started
    _ok(_engine(context).delivered_before_read(_project(context).full_name(dp.WAREHOUSE), context.comparison_run))


@then("the comparison still runs to its end")
def step_comparison_ends(context):
    _project(context).let_list_go()  # a comparison held part way (several-triggers) is let go first
    _ok(_engine(context).run_succeeded(context.comparison_run))


# -- readiness: the flows that wait ---------------------------------------------------------


@given('the flow "{flow:Name}" waits for orders and order lines, each read through the day')
def step_waits_orders_and_lines(context, flow):
    _report_given(context, ep.Report(flow, ep.DAY, [("orders", None), ("order_lines", None)]), lines=True)


@given('the flow "{flow:Name}" waits for orders delivered to the route "{route:Name}" through the day')
def step_waits_delivered(context, flow, route):
    _warehouse(route)
    _report_given(context, ep.Report(flow, ep.DAY, [("orders", route)]))


@given('the flow "{flow:Name}" waits for orders read through the day')
def step_waits_orders(context, flow):
    _report_given(context, ep.Report(flow, ep.DAY, [("orders", None)]))


@given('the flow "{flow:Name}" waits for orders read through the day, split by shop')
def step_waits_orders_by_shop(context, flow):
    _report_given(context, ep.Report(flow, ep.DAY, [("orders", None)], split="shop"))


@given('the flow "{flow:Name}" waits for orders pushed by the shop, read through each hour, with a quiet time of '
       "{seconds:d} seconds")  # fmt: skip
def step_waits_pushed_hourly(context, flow, seconds):
    _report_given(context, ep.Report(flow, ep.HOUR, [("orders", None)], quiet_s=seconds), orders_kind=ep.FULL_EVENTS)


@given('the flow "{flow:Name}" waits for orders whose events only name the order, read through each hour, with a quiet '
       "time of {seconds:d} seconds")  # fmt: skip
def step_waits_triggered_hourly(context, flow, seconds):
    report = ep.Report(flow, ep.HOUR, [("orders", None)], quiet_s=seconds)
    _report_given(context, report, orders_kind=ep.TRIGGER_EVENTS)


@given('orders are delivered to the route "{route:Name}" by a flow of their own')
def step_orders_delivered(context, route):
    _warehouse(route)
    context.world.screen.note("%s sends the orders to %s" % (dp.ORDERS_FLOW, dp.WAREHOUSE))


@given("the orders of shop {shop:d} of {day:Day} were read")
def step_orders_of_shop_read(context, shop, day):
    _read_orders_of(context, day, shop=shop, ids=[order_id + 100 for order_id in ORDERS_OF_A_DAY])


@given('"{flow:Name}" is switched off')
def step_flow_off(context, flow):
    _engine(context).switch_off(flow)


@given('"{flow:Name}" has started for {day:Day}')
def step_has_started(context, flow, day):
    _read_orders_of(context, day)
    _ok(context.readiness.ran(flow, rd.day_start(day), 1))


@given("the orders of {day:Day} are read, after the day has ended")
def step_orders_are_read(context, day):
    _read_orders_of(context, day)


@given("no orders of shop {shop:d} were read for {day:Day}")
def step_no_orders_of_shop(context, shop, day):
    read = [order for order in context.data_commands.orders.values() if (order.shop, order.day) == (shop, day)]
    assert not read, "orders of shop %d were read for %s: %r" % (shop, day, read)


# -- readiness: what the user and the operator do --------------------------------------------


@when("the user reads the orders of {day:Day}, after the day has ended")
def step_reads_orders_of_day(context, day):
    _read_orders_of(context, day)


@when("the user reads the orders, and then the order lines, of {day:Day}, after the day has ended")
def step_reads_orders_and_lines(context, day):
    _read_orders_of(context, day)
    _read_lines_of(context, day)


@when("the user reads the orders of shop {shop:d} of {day:Day}, after the day has ended, but none of shop {other:d}")
def step_reads_one_shop(context, shop, day, other):
    _read_orders_of(context, day, shop=shop)


def _read_from_closing_shop(context, day, closed_through):
    """The day's orders named by events and fetched from a shop that says it is closed through that time."""
    _project(context).declare_closing_shop()
    _project(context).record_declared()
    at = rd.day_start(day) + timedelta(hours=9)
    _project(context).shop_holds_day(ORDERS_OF_A_DAY, SHOP, at)
    _project(context).shop_closes_through(closed_through)
    events = [ec.trigger_event(order_id, time=at) for order_id in ORDERS_OF_A_DAY]
    _push(context, *events)
    for event in events:  # fetched and sealed: the shop's word is kept
        _ok(context.event_commands.event_done_within(event["id"], WITHIN_A_ROUTE_S))


@when("the user reads the orders of {day:Day} from a shop that says the day is closed")
def step_reads_closed_day(context, day):
    _read_from_closing_shop(context, day, rd.day_start(day) + timedelta(days=1))


@when("the user reads the orders of {day:Day} from a shop that says the day is closed through noon")
def step_reads_closed_through_noon(context, day):
    _read_from_closing_shop(context, day, rd.day_start(day) + timedelta(hours=12))


@when("the user reads the orders of {first:d} and {day:Day}, after both days have ended")
def step_reads_two_days(context, first, day):
    _read_orders_of(context, day.replace(day=first))
    _read_orders_of(context, day, ids=[order_id + len(ORDERS_OF_A_DAY) for order_id in ORDERS_OF_A_DAY])


@when('the operator closes {day:Day} of "{flow:Name}" for shop {shop:d}, giving the reason "{reason:Name}"')
def step_operator_closes(context, day, flow, shop, reason):
    context.close_reason = reason
    context.readiness.close(flow, day, shop, reason)


@when("the shop sends events for orders {first:d} and {second:d} during an hour, and none for {seconds:d} seconds "
      "after it ends")  # fmt: skip
def step_sends_in_an_hour(context, first, second, seconds):
    at = context.readiness.last_hour() + timedelta(minutes=EVENT_HOUR_MINUTES)
    _push(context, ec.full_event(first, "paid", time=at), ec.full_event(second, "paid", time=at))
    context.readiness.quiet_for(seconds)


@when("the shop sends an event naming order {order_id:d} during an hour, and none for {seconds:d} seconds after it "
      "ends")  # fmt: skip
def step_sends_trigger_in_an_hour(context, order_id, seconds):
    at = context.readiness.last_hour() + timedelta(minutes=EVENT_HOUR_MINUTES)
    _push(context, ec.trigger_event(order_id, time=at))
    context.readiness.quiet_for(seconds)


@when('the server starting "{flow:Name}" is stopped while it starts it, and started again')
def step_server_stopped_while_firing(context, flow):
    context.readiness.stop_server_while_firing()


@when("the user reads a late order {order_id:d} of {day:Day}")
def step_reads_late(context, order_id, day):
    _read_orders_of(context, day, ids=[order_id])


@when("the user reads a late order {order_id:d} of {day:Day}, and later the late order {again:d} again with a new "
      "status")  # fmt: skip
def step_reads_late_twice(context, order_id, day, again):
    _read_orders_of(context, day, ids=[order_id])
    context.readiness.until_runs(ep.DAILY_REPORT, rd.day_start(day), 2)
    context.data_commands.read_one_again(again, amount=CHANGED_AMOUNT, setup=True)


# -- readiness: what started and what waits ----------------------------------------------------


@then('the day {day:Day} of "{flow:Name}" is waiting for orders')
def step_waiting_for_orders(context, day, flow):
    _ok(context.readiness.stays(flow, rd.day_start(day), None, rd.WAITING, dp.ORDERS))


@then('the day {day:Day} of "{flow:Name}" is waiting for order lines')
def step_waiting_for_lines(context, day, flow):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), None, rd.WAITING, ep.ORDER_LINES))


@then('the day {day:Day} of "{flow:Name}" is waiting for orders to reach "{route:Name}"')
def step_waiting_for_route(context, day, flow, route):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), None, rd.WAITING, dp.ORDERS, route))


@then('the day {day:Day} of "{flow:Name}" for shop {shop:d} is waiting for orders')
def step_shop_waiting(context, day, flow, shop):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), shop, rd.WAITING, dp.ORDERS))


@then('the day {day:Day} of "{flow:Name}" is waiting because the flow is switched off')
def step_waiting_switched_off(context, day, flow):
    _ok(context.readiness.stays(flow, rd.day_start(day), None, rd.WAITING, rd.SWITCHED_OFF))


@then('the day {day:Day} of "{flow:Name}" is ready, waiting for the readiness interval')
def step_ready_for_interval(context, day, flow):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), None, rd.READY, rd.INTERVAL))


@then('the day {day:Day} of "{flow:Name}" is warned about late orders')
def step_warned(context, day, flow):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), None, rd.WARNED))


@then('the day {day:Day} of "{flow:Name}" shows its late orders ignored')
def step_ignored(context, day, flow):
    _ok(context.readiness.comes_to(flow, rd.day_start(day), None, rd.IGNORED))


@then('that hour of "{flow:Name}" is waiting for orders')
def step_hour_waiting(context, flow):
    _ok(context.readiness.stays(flow, context.readiness.hour, None, rd.WAITING, dp.ORDERS))


@then('"{flow:Name}" has not started')
def step_not_started(context, flow):
    _ok(context.readiness.has_not_started(flow))


@then('"{flow:Name}" has run once, for {day:Day}')
@then('"{flow:Name}" has run once for {day:Day}')
@then('"{flow:Name}" starts once for {day:Day}')
def step_ran_once(context, flow, day):
    _ok(context.readiness.ran(flow, rd.day_start(day), 1))


@then('"{flow:Name}" has run twice for {day:Day}')
def step_ran_twice(context, flow, day):
    _ok(context.readiness.ran(flow, rd.day_start(day), 2))


@then('"{flow:Name}" has run once, for shop {shop:d} on {day:Day}')
def step_ran_once_for_shop(context, flow, shop, day):
    _ok(context.readiness.ran(flow, rd.day_start(day), 1, split=shop))


@then('"{flow:Name}" has run once, for that hour')
def step_ran_for_hour(context, flow):
    _ok(context.readiness.ran(flow, context.readiness.hour, 1))


@then("the warehouse holds the orders of {day:Day}")
def step_warehouse_holds_day(context, day):
    _engine(context).running()
    ids = [order.order_id for order in context.data_commands.orders.values() if order.day == day]
    _ok(_project(context).holds_keys_within(ids, WITHIN_A_ROUTE_S))


@then('once the warehouse is back and the orders are applied, "{flow:Name}" has run once, for {day:Day}')
def step_back_then_ran(context, flow, day):
    context.deliveries.until_failed(1, WITHIN_A_ROUTE_S)  # failed while down, before it is back
    _project(context).back()
    context.deliveries.retry_once_failed(1, WITHIN_A_ROUTE_S)
    _ok(context.readiness.ran(flow, rd.day_start(day), 1))


@then('the audit log records the operator closing {day:Day} of "{flow:Name}" for shop {shop:d}, with the reason')
def step_close_audited(context, day, flow, shop):
    _ok(context.audit_log.period_close_problems(day, shop, context.close_reason))


# -- newest-version-wins: a comparison beside the events --------------------------------------------------


def _comparison_held(context):
    """A comparison of the orders queued, its list held once the shop has read every order it has, not yet stored."""
    _project(context).hold_list()
    context.comparison_run = _engine(context).queue_run(dp.ORDERS_FLOW)
    context.comparison_read = _engine(context).read_claimed(context.comparison_run)
    _ok(_project(context).list_given_within(WITHIN_A_ROUTE_S))


def _event_reached(context, order_id, status):
    """The event naming the order pushed, and the warehouse holding it with that status."""
    _push(context, ec.trigger_event(order_id))
    _ok(_project(context).holds_within(order_id, status, WITHIN_A_ROUTE_S))


@given('a dataset of orders whose events only name the order, which the shop can list in full, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_orders_listed_fetching(context, route):
    _warehouse(route)
    _orders_given(context, ep.LISTED_FETCHING)


@given('the warehouse holds order {order_id:d}, status "{status:Name}"')
@given('the warehouse holds order {order_id:d}, status "{status:Name}", which the shop\'s system still has')
def step_warehouse_holds(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    whole = _project(context).sends_whole_records()
    _push(context, ec.full_event(order_id, status) if whole else ec.trigger_event(order_id))
    _ok(_project(context).holds_within(order_id, status, WITHIN_A_ROUTE_S))


@given('a comparison of the orders is running, and has read order {order_id:d} as "{status:Name}"')
def step_comparison_read(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    _comparison_held(context)


@given("a comparison of the orders is running, and has read every order the shop had")
def step_comparison_read_all(context):
    _project(context).shop_holds(ORDERS_OF_A_DAY[0], status="paid")
    _comparison_held(context)


@given("the shop shipped order {order_id:d} since, and its event reached the warehouse")
def step_shipped_since(context, order_id):
    _project(context).shop_holds(order_id, status="shipped")
    _event_reached(context, order_id, "shipped")


@given("the shop made order {order_id:d} since, and its event reached the warehouse")
def step_made_since(context, order_id):
    _project(context).shop_holds(order_id, status="paid")
    _event_reached(context, order_id, "paid")


@given("the shop removed order {order_id:d} since, and its event deleted it at the warehouse")
def step_removed_since(context, order_id):
    _project(context).shop_forgets(order_id)
    event = ec.trigger_event(order_id)
    _push(context, event)
    # Sealed while the comparison runs: the warehouse may never have held the order, so its absence alone says nothing.
    _ok(context.event_commands.event_done_within(event["id"], WITHIN_A_ROUTE_S))
    _ok(_project(context).deleted_within(order_id, WITHIN_A_ROUTE_S))


@given("the shop is being asked for order {order_id:d}, and has not answered")
def step_being_asked(context, order_id):
    _project(context).shop_holds(order_id, status="paid")
    _project(context).hold_fetch(order_id)
    _push(context, ec.trigger_event(order_id))
    _ok(_project(context).fetch_waiting_within(order_id, WITHIN_A_ROUTE_S))


@given('a comparison that read order {order_id:d} as "{status:Name}" ends meanwhile')
def step_comparison_ends_meanwhile(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    context.comparison_run = _engine(context).queue_run(dp.ORDERS_FLOW)
    _ok(_engine(context).run_succeeded(context.comparison_run))


@when("the shop ships order {order_id:d} and sends an event naming it")
def step_ships_and_sends(context, order_id):
    _project(context).shop_holds(order_id, status="shipped")
    _push(context, ec.trigger_event(order_id))


@when('the shop answers that order {order_id:d} is "{status:Name}"')
def step_shop_answers(context, order_id, status):
    _project(context).shop_holds(order_id, status=status)
    _project(context).let_fetch_go(order_id)


@when("the comparison ends")
def step_comparison_ends(context):
    _project(context).let_list_go()
    context.workers.run_ended(context.comparison_run)


@when("the comparison ends and is delivered")
def step_comparison_ends_delivered(context):
    _project(context).let_list_go()
    _ok(_engine(context).run_succeeded(context.comparison_run))
    _ok(_engine(context).deliveries_settled(_project(context).full_name(dp.WAREHOUSE), WITHIN_A_ROUTE_S))


@then('the warehouse holds order {order_id:d}, status "{status:Name}"')
def step_holds_now(context, order_id, status):
    _ok(_project(context).holds_within(order_id, status, WITHIN_A_ROUTE_S))


@then("the comparison of the orders is still running")
def step_comparison_still_running(context):
    state = _engine(context).task_state(context.comparison_read)
    assert state == "claimed", "the comparison's read is %s" % state


@then('the warehouse still holds order {order_id:d}, status "{status:Name}"')
def step_still_holds_status(context, order_id, status):
    held = _project(context).status_held(order_id)
    assert held == [status], "the warehouse holds order %d with the statuses %r" % (order_id, held)


@then("the warehouse still holds order {order_id:d}")
def step_still_holds(context, order_id):
    assert _project(context).postings_of(order_id), "the warehouse holds no order %d" % order_id


@then("the warehouse still holds no order {order_id:d}")
def step_still_holds_none(context, order_id):
    held = _project(context).postings_of(order_id)
    assert not held, "the warehouse holds order %d: %r" % (order_id, held)


@then('the warehouse was never sent order {order_id:d} as "{older:Name}" after "{newer:Name}"')
def step_never_sent_older(context, order_id, older, newer):
    sent = _project(context).statuses_sent(order_id)
    after = sent[sent.index(newer) + 1 :] if newer in sent else []
    assert newer in sent and older not in after, "the warehouse was sent order %d as %r, in that order" % (order_id, sent)


@then("within {seconds:d} seconds the shop's system was asked for order {order_id:d} twice: for its event, and once more")
def step_asked_twice(context, seconds, order_id):
    _ok(_project(context).asks_come_to(order_id, 2, seconds))


@then("within {seconds:d} seconds order {order_id:d} is set aside, saying it kept changing while it was read")
def step_set_aside_kept_changing(context, seconds, order_id):
    _ok(context.event_commands.set_aside_kept_changing_within(order_id, dp.WAREHOUSE, seconds))


# -- newest-version-wins: a comparison needs a fetch ------------------------------------------------------


@given("a flow on a schedule, whose orders the shop pushes as events and can list in full, but not fetch one by one")
def step_scheduled_listing_project(context):
    context.project_commands.started_flow("shop-flows", "orders-sync")
    context.project_commands.orders_listed_without_fetch(pushed=True)


@given("a flow with no schedule, whose orders the shop pushes as events and can list in full, but not fetch one by one")
def step_unscheduled_listing(context):
    _orders_given(context, ep.LISTED_UNSCHEDULED)


@given("the operator has given the flow a schedule")
def step_operator_schedule(context):
    _engine(context).give_schedule(dp.ORDERS_FLOW, ep.LISTED_SCHEDULE)


@then("the check fails, saying the orders' source must be able to fetch an order by its key")
def step_check_needs_fetch(context):
    _ok(context.project_commands.exited(pc.FAILING))
    _ok(context.project_commands.says(pc.COMPARISON_WITHOUT_FETCH, pc.FETCH))


@then("it fails, saying the orders' source must be able to fetch an order by its key")
def step_comparison_needs_fetch(context):
    _ok(context.workers.run_failed_saying(context.comparison_run, *ep.COMPARISON_NEEDS_FETCH))


@then('an event with order {order_id:d}, status "{status:Name}", still reaches the warehouse within {seconds:d} seconds')
def step_event_still_reaches(context, order_id, status, seconds):
    _push(context, ec.full_event(order_id, status))
    _ok(_project(context).holds_within(order_id, status, seconds))


# -- newest-version-wins: an event that says a record was deleted -------------------------------------------


@given("a dataset of orders pushed by the shop as events, which the shop can't fetch one by one, delivered to the route "
       '"{route:Name}"')  # fmt: skip
def step_orders_pushed_no_fetch(context, route):
    _warehouse(route)
    _orders_given(context, ep.FULL_EVENTS)


@given('a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the route '
       '"{route:Name}"')  # fmt: skip
def step_orders_pushed_fetching(context, route):
    _warehouse(route)
    _orders_given(context, ep.TRIGGER_EVENTS)


# -- sync-by-id: the same orders, delivered to two routes (record_sync_steps.py syncs them) -------------------


def _two_routes(route, other):
    assert (route, other) == (dp.WAREHOUSE, dp.CRM), "the project's orders go to %r and %r, not %r and %r" % (
        dp.WAREHOUSE, dp.CRM, route, other)  # fmt: skip


@given('a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes '
       '"{route:Name}" and "{other:Name}"')  # fmt: skip
def step_orders_pushed_fetching_two_routes(context, route, other):
    _two_routes(route, other)
    _project(context).routes = [dp.WAREHOUSE, dp.CRM]
    _orders_given(context, ep.TRIGGER_EVENTS)


@given('a dataset of orders pushed by the shop as events, which the shop can fetch by its key, delivered to the routes '
       '"{route:Name}" and "{other:Name}", where the warehouse\'s rules hold any order for approval')  # fmt: skip
def step_orders_pushed_fetching_two_routes_held(context, route, other):
    step_orders_pushed_fetching_two_routes(context, route, other)
    context.record_sync.rules_hold_any_order(dp.WAREHOUSE)


@given('a dataset of orders read by their change time, delivered to the route "{route:Name}"')
def step_orders_by_change_time(context, route):
    _warehouse(route)
    _project(context).give_orders(ep.BY_CHANGE_TIME)


@when("the shop sends an event saying order {order_id:d} was deleted")
def step_sends_deleted(context, order_id):
    context.asks_before = _project(context).asks_for(order_id)
    event = ec.deleted_event(order_id)
    context.deleted_event = event["id"]
    _push(context, event)


@then("the shop's system is asked for order {order_id:d}")
def step_shop_asked(context, order_id):
    _ok(_project(context).asks_come_to(order_id, context.asks_before + 1, WITHIN_A_ROUTE_S))
    _ok(context.event_commands.event_done_within(context.deleted_event, WITHIN_A_ROUTE_S))
