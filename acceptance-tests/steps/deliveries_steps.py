"""Steps of the deliveries capability: a project's orders delivered to a test
warehouse by a worker, and the ledger seen with `fcon data` and acted on with
`fcon deliveries` (pages/delivery_project.py, pages/delivery_commands.py).
The reads reuse the stored-data page object and its types (Day, OrderIds).

Every quoted value is a Name: text with no quote in it."""

from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import delivery_commands as dc
from pages import delivery_project as dp
from pages.data_commands import CHANGED_AMOUNT, day_of


# The types these steps share with the stored-data and server-commands steps, registered here
# too: step files load in name order, and a pattern needs its types when it is registered.
@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern(r"\d{1,2} [A-Z][a-z]{2} \d{4}")
def _day(text):
    """A day as a scenario writes it: '18 Oct 2026'."""
    return day_of(text)


@parse.with_pattern(r"\d+(?:, \d+)*(?: and \d+)?")
def _ids(text):
    """Orders as a scenario writes them: '1001, 1002 and 1003'."""
    return [int(number) for number in text.replace(" and ", ", ").split(", ")]


register_type(Name=_name, Day=_day, OrderIds=_ids)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _local(route):
    """The routes the scenarios name are the project's own."""
    assert route in (dp.WAREHOUSE, dp.LEDGER, dp.WAREHOUSE_LINES), "the project has no route %r" % route
    return route


def _give_orders(context, route, replaces_slices=False, approval=False, blocks=None):
    """The scenario's project, its orders going to the route, recorded; the reads go into its dataset."""
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)
    context.delivery_project.give(replaces_slices=replaces_slices)
    context.data_commands.use_dataset(context.delivery_project.orders_dataset)
    if approval:
        context.deliveries.needs_approval(route)
    if blocks is not None:
        context.deliveries.in_blocks_of(route, blocks)


def _state(context, version, state, slice_name=None):
    delivery, shown = context.deliveries.delivery(version, slice_name)
    assert delivery.get("state") == state, "version %d is %r, not %r; %s" % (
        version, delivery.get("state"), state, shown)  # fmt: skip
    return delivery, shown


# -- the project and its routes ------------------------------------------------


@given('a dataset of orders, split by shop and by day, delivered to the route "{route:Name}"')
def step_orders_to_route(context, route):
    _give_orders(context, route)


@given('a dataset of orders, split by shop and by day, delivered to the route "{route:Name}" in blocks of {size:d}')
def step_orders_in_blocks(context, route, size):
    _give_orders(context, route, blocks=size)


@given('a dataset of orders, split by shop and by day, delivered to the route "{route:Name}", which replaces whole '
       "slices")  # fmt: skip
def step_orders_replacing_slices(context, route):
    _give_orders(context, route, replaces_slices=True)


@given('a dataset of orders, split by shop and by day, delivered to the route "{route:Name}", which needs approval')
def step_orders_needing_approval(context, route):
    _give_orders(context, route, approval=True)


@given('a dataset of orders on "{environment:Name}", delivered to the route "{route:Name}", which needs approval')
def step_orders_on_environment(context, environment, route):
    context.server_commands.start(environment)
    _give_orders(context, route, approval=True)


@given('a dataset of order lines, delivered to the route "{route:Name}", whose parent is the order on "{parent:Name}"')
def step_order_lines(context, route, parent):
    assert (route, parent) == (dp.WAREHOUSE_LINES, dp.WAREHOUSE), "the project's lines go to %s" % dp.WAREHOUSE_LINES
    context.delivery_project.add_lines()


@given('a dataset of order lines, delivered to the route "{route:Name}", whose parent is the order on "{parent:Name}",'
       " waiting at most {seconds:d} second")  # fmt: skip
def step_order_lines_waiting_at_most(context, route, parent, seconds):
    step_order_lines(context, route, parent)
    context.deliveries.wait_limit(route, seconds)


@given('the route "{route:Name}" is switched off')
def step_route_switched_off(context, route):
    context.deliveries.switch_off(_local(route))


@given('the route "{route:Name}" is paused')
def step_route_paused(context, route):
    context.deliveries.pause(_local(route))


@when('the route "{route:Name}" is switched on again')
def step_route_switched_on(context, route):
    context.deliveries.switch_on(_local(route))


@when('the route "{route:Name}" is added to the dataset')
def step_route_added(context, route):
    context.delivery_project.add_route(_local(route))


# -- the warehouse ------------------------------------------------------------------


@given("the warehouse is down")
def step_warehouse_down(context):
    context.delivery_project.down()


@given("the warehouse already holds order {order_id:d} as it is")
def step_warehouse_holds_already(context, order_id):
    context.delivery_project.holds_already(order_id)


@given('the warehouse refuses order {order_id:d}, saying "{reason:Name}"')
def step_warehouse_refuses(context, order_id, reason):
    context.delivery_project.refuse(order_id, reason)


@given("the warehouse now takes order {order_id:d}")
def step_warehouse_takes(context, order_id):
    context.delivery_project.take(order_id)


@given("the warehouse refuses every undo")
def step_refuses_undos(context):
    context.delivery_project.refuse_undos()


@given("the warehouse asks to be tried again, once")
def step_asks_to_try_again_once(context):
    context.delivery_project.asks_to_try_again_once()


@given('the warehouse fails every delivery of "{name:Name}"')
def step_warehouse_fails_slice(context, name):
    context.delivery_project.fail_slice(*dp.shop_and_day(name))


# -- reads -------------------------------------------------------------------------------


@given("the user has read order {order_id:d} of shop {shop:d}, ordered on {day:Day}")
def step_has_read_one_order(context, order_id, shop, day):
    context.data_commands.read_orders([order_id], shop, day, setup=True)


@when("the user reads order {order_id:d} of shop {shop:d}, ordered on {day:Day}")
def step_reads_one_order(context, order_id, shop, day):
    context.data_commands.read_orders([order_id], shop, day)


@given("the user has read orders {ids:OrderIds} of shop {shop:d}, ordered on {day:Day}, and delivered to the warehouse")
def step_has_read_orders_and_delivered(context, ids, shop, day):
    context.data_commands.read_orders(ids, shop, day, setup=True)
    context.deliveries.delivered_as_setup()


@given("the user has read the same three orders again, with order {order_id:d}'s amount changed")
def step_has_read_again_one_changed(context, order_id):
    context.data_commands.read_again(changed=order_id, setup=True)


@given("the user has read the same three orders of {day:d} {month:w} again, with order {order_id:d}'s amount changed")
def step_has_read_day_again_one_changed(context, day, month, order_id):
    context.data_commands.read_again_of_day(day, month, changed=order_id, setup=True)


@given("the user has read order {order_id:d} again, now ordered on {day:Day}")
def step_has_read_moved(context, order_id, day):
    context.data_commands.read_one_again(order_id, day=day, setup=True)


@given("the user has read that slice in full, and it returns orders {ids:OrderIds} only")
def step_has_read_in_full(context, ids):
    result = context.data_commands.read_slice_in_full(ids)
    assert result.ended_well(), "the complete read did not end well; %r" % result


@given("the user has read order line {line_id:d} of order {order_id:d}")
def step_has_read_order_line(context, line_id, order_id):
    context.data_commands.read_order_line(context.delivery_project.lines_dataset, line_id, order_id, setup=True)


# -- delivering -------------------------------------------------------------------------


@given("the stored records of version {version:d} are gone, as after a database restore")
def step_stored_records_gone(context, version):
    context.deliveries.remove_stored_records(version)


@given("the user has delivered to the warehouse")
def step_has_delivered(context):
    context.deliveries.delivered_as_setup()


@given("the user has delivered the order lines to the warehouse")
def step_has_delivered_lines(context):
    context.deliveries.delivered_as_setup(dp.WAREHOUSE_LINES)


@when("the user delivers to the warehouse")
def step_delivers(context):
    context.deliveries.deliver_to_warehouse()


@when("the pause ends, and the user delivers to the warehouse")
def step_pause_ends(context):
    context.deliveries.end_pause(dp.WAREHOUSE)
    context.deliveries.deliver_to_warehouse()


@when("the user reads order {order_id:d} of shop {shop:d}, ordered on {day:Day}, and delivers to the warehouse")
def step_reads_one_and_delivers(context, order_id, shop, day):
    context.data_commands.read_orders([order_id], shop, day, setup=True)
    context.deliveries.deliver_to_warehouse()


@when("the user reads order {order_id:d} again, with its amount changed, and delivers to the warehouse")
def step_reads_changed_and_delivers(context, order_id):
    context.data_commands.read_one_again(order_id, amount=CHANGED_AMOUNT, setup=True)
    context.deliveries.deliver_to_warehouse()


@when("the wait limit has passed, and the user delivers the order lines to the warehouse")
def step_wait_limit_passed(context):
    context.deliveries.wait_past_limit()
    context.deliveries.deliver(dp.WAREHOUSE_LINES)


@given("the worker delivering was killed after the warehouse took the first two orders, before the hub recorded them")
def step_worker_killed_before_recorded(context):
    context.delivery_project.kill_after_writing()
    context.deliveries.killed_part_way()
    held = context.delivery_project.keys_held()
    assert len(held) == 2, "the warehouse holds %r, not the first two orders" % held


@given("the worker delivering was killed after the hub recorded the first two orders")
def step_worker_killed_after_recorded(context):
    context.delivery_project.kill_before_second_block()
    context.deliveries.killed_part_way()
    held = context.delivery_project.keys_held()
    assert len(held) == 2, "the warehouse holds %r, not the first two orders" % held


# -- the operator's moves ---------------------------------------------------------------


@when("the warehouse is back, and the user sends the failed delivery of version {version:d} again and delivers to "
      "the warehouse")  # fmt: skip
def step_back_and_retry(context, version):
    context.delivery_project.back()
    context.deliveries.ended_well(context.deliveries.retry(version))
    context.deliveries.deliver_to_warehouse()


@when('the user reverses the delivery of version {version:d}, saying "{reason:Name}", and delivers to the warehouse')
def step_reverses(context, version, reason):
    context.deliveries.ended_well(context.deliveries.reverse(version, reason))
    context.deliveries.deliver_to_warehouse()


@when('the warehouse takes that slice again, and the user skips the delivery of version {version:d}, saying '
      '"{reason:Name}", and delivers to the warehouse')  # fmt: skip
def step_skips(context, version, reason):
    context.delivery_project.take_failed_slice()
    context.deliveries.ended_well(context.deliveries.skip(version, reason))
    context.deliveries.deliver_to_warehouse()


@when("the warehouse is back, and the user supersedes the failed delivery of version {version:d} by version "
      "{later:d}, and delivers to the warehouse")  # fmt: skip
def step_back_and_supersede(context, version, later):
    context.delivery_project.back()
    context.deliveries.ended_well(context.deliveries.supersede(version, later))
    context.deliveries.deliver_to_warehouse()


@when("the user supersedes the failed delivery of version {version:d} by version {later:d}")
def step_supersedes(context, version, later):
    context.deliveries.supersede(version, later)


@when('the user replays version {version:d} to the warehouse, saying "{reason:Name}", and delivers to the warehouse')
def step_replays_and_delivers(context, version, reason):
    context.deliveries.ended_well(context.deliveries.replay(version, reason))
    context.deliveries.deliver_to_warehouse()


@when('the user replays version {version:d} to the warehouse, saying "{reason:Name}"')
def step_replays(context, version, reason):
    context.deliveries.replay(version, reason)


@when("the user sends order {order_id:d}'s set-aside record again, and delivers to the warehouse")
def step_resends(context, order_id):
    context.deliveries.ended_well(context.deliveries.resend(order_id))
    context.deliveries.deliver_to_warehouse()


@when("the user dismisses order {order_id:d}'s set-aside record, saying \"{reason:Name}\"")
def step_dismisses(context, order_id, reason):
    context.deliveries.ended_well(context.deliveries.dismiss(order_id, reason))


@when("the user corrects the warehouse's id for order {order_id:d} to \"{dest_id:Name}\", saying \"{reason:Name}\"")
def step_corrects_id(context, order_id, dest_id, reason):
    context.deliveries.ended_well(context.deliveries.correct_xref(order_id, dest_id, reason))


@when("the user follows order {order_id:d} on the route \"{route:Name}\"")
def step_follows_on_route(context, order_id, route):
    context.followed = (order_id, context.deliveries.follow(order_id, _local(route)))


@when('an approver approves the hold on version {version:d}, saying "{reason:Name}", and the user delivers to the '
      "warehouse")  # fmt: skip
def step_approver_approves(context, version, reason):
    answer = context.deliveries.decide(dc.APPROVE, version, reason)
    assert answer.exit_code == 0, "the hold was not approved: %r" % answer
    context.deliveries.deliver_to_warehouse()


@when('an approver rejects the hold on version {version:d}, saying "{reason:Name}"')
def step_approver_rejects(context, version, reason):
    answer = context.deliveries.decide(dc.REJECT, version, reason)
    assert answer.exit_code == 0, "the hold was not rejected: %r" % answer


# -- the ledger --------------------------------------------------------------------------


@then('the route "{route:Name}" has {count:d} delivery, of version {version:d} of "{name:Name}", waiting')
def step_route_has_one_waiting(context, route, count, version, name):
    listed = context.deliveries.deliveries(_local(route))
    found = [(each.get("version"), each.get("slice"), each.get("state")) for each in listed]
    assert found == [(version, name, dc.WAITING_STATE)] * count, "the route has %r" % found


@then('the route "{route:Name}" has no deliveries')
def step_route_has_none(context, route):
    listed = context.deliveries.deliveries(_local(route))
    assert listed == [], "the route has %r" % listed


@then("the delivery of version {version:d} is applied")
def step_applied(context, version):
    _state(context, version, dc.APPLIED)


@then("the deliveries of versions {first:d} and {second:d} are applied")
def step_both_applied(context, first, second):
    _state(context, first, dc.APPLIED)
    _state(context, second, dc.APPLIED)


@then("the delivery of version {version:d} is applied, with {applied:d} applied and {current:d} already current")
def step_applied_with_current(context, version, applied, current):
    delivery, shown = _state(context, version, dc.APPLIED)
    counts = delivery.get("counts") or {}
    assert (counts.get("applied"), counts.get("already_current")) == (applied, current), "counts %r; %s" % (
        counts, shown)  # fmt: skip


@then("the delivery of version {version:d} is applied, with {applied:d} applied and {refused:d} refused")
def step_applied_with_refused(context, version, applied, refused):
    delivery, shown = _state(context, version, dc.APPLIED)
    counts = delivery.get("counts") or {}
    assert (counts.get("applied"), counts.get("refused")) == (applied, refused), "counts %r; %s" % (counts, shown)


@then('the delivery of version {version:d} of "{name:Name}" is failed')
def step_slice_failed(context, version, name):
    _state(context, version, dc.FAILED, name)


@then('the delivery of version {version:d} of "{name:Name}" is applied')
def step_slice_applied(context, version, name):
    _state(context, version, dc.APPLIED, name)


@then('the delivery of version {version:d} of "{name:Name}" is waiting behind version {earlier:d}')
def step_waiting_behind(context, version, name, earlier):
    delivery, shown = _state(context, version, dc.WAITING_STATE, name)
    assert delivery.get("waits_behind") == earlier, "it waits behind %r; %s" % (delivery.get("waits_behind"), shown)


@then("the delivery of version {version:d} shows a failed attempt, saying the warehouse could not be reached")
def step_failed_attempt(context, version):
    delivery, shown = context.deliveries.delivery(version)
    failed = [each for each in delivery.get("attempts") or []
              if each.get("state") == dc.FAILED and dp.COULD_NOT_BE_REACHED in (each.get("error_message") or "")]  # fmt: skip
    assert failed, "no failed attempt saying %r; %s" % (dp.COULD_NOT_BE_REACHED, shown)


@then('the delivery of version {version:d} is reversed, saying "{reason:Name}"')
def step_reversed(context, version, reason):
    delivery, shown = _state(context, version, dc.REVERSED)
    assert delivery.get("reason") == reason, "the reason is %r; %s" % (delivery.get("reason"), shown)


@then("the delivery of version {version:d} is lost, saying its orders come again only when they change at the source")
def step_lost(context, version):
    delivery, shown = _state(context, version, dc.LOST)
    assert dc.LOST_ADVICE in (delivery.get("reason") or ""), "the reason is %r; %s" % (delivery.get("reason"), shown)


@then('the delivery of version {version:d} is skipped, saying "{reason:Name}"')
def step_skipped(context, version, reason):
    delivery, shown = _state(context, version, dc.SKIPPED)
    assert delivery.get("reason") == reason, "the reason is %r; %s" % (delivery.get("reason"), shown)


@then("the delivery of version {version:d} is superseded by version {later:d}")
def step_superseded(context, version, later):
    delivery, shown = _state(context, version, dc.SUPERSEDED)
    assert delivery.get("superseded_by") == later, "superseded by %r; %s" % (delivery.get("superseded_by"), shown)


@then('the route "{route:Name}" has a replay of version {version:d}, applied, saying "{reason:Name}"')
def step_replay_applied(context, route, version, reason):
    listed = context.deliveries.deliveries(_local(route))
    replays = [each for each in listed if each.get("replay_of") and each.get("version") == version]
    assert [(each.get("state"), each.get("reason")) for each in replays] == [(dc.APPLIED, reason)], listed


@then('the route "{route:Name}" has a starting delivery of "{name:Name}" with {count:d} orders, followed by version '
      "{version:d}")  # fmt: skip
def step_starting_then_version(context, route, name, count, version):
    listed = [each for each in context.deliveries.deliveries(_local(route)) if each.get("slice") == name]
    found = [(each.get("kind"), each.get("records") if each.get("kind") == dc.STARTING else each.get("version"))
             for each in listed]  # fmt: skip
    assert found == [(dc.STARTING, count), (dc.LIVE, version)], "the deliveries of %r: %r" % (name, listed)


@then('the route "{route:Name}" has a starting delivery of "{name:Name}" with {count:d} orders')
def step_starting(context, route, name, count):
    listed = [each for each in context.deliveries.deliveries(_local(route)) if each.get("slice") == name]
    starting = [each for each in listed if each.get("kind") == dc.STARTING and each.get("records") == count]
    assert len(starting) == 1, "the deliveries of %r: %r" % (name, listed)


@then('the route "{route:Name}" says it restarted from the current state, with the date')
def step_says_restarted(context, route):
    starts = context.deliveries.ledger(_local(route)).get(dc.ROUTE_STARTS) or []
    assert any(dc.restarted_today(start) for start in starts), "the route's starts: %r" % starts


# -- a refused move ---------------------------------------------------------------------


@then("the command fails, saying version {version:d} holds only changes")
def step_fails_only_changes(context, version):
    _ok(context.deliveries.refused(dc.ONLY_CHANGES % version))


@then("the replay is refused, naming version {version:d} as applied on the route")
def step_replay_refused(context, version):
    _ok(context.deliveries.refused(dc.NEWER_VERSION % version, dc.APPLIED))


# -- set-aside and waiting records ---------------------------------------------------------


@then('order {order_id:d} is set aside on the route "{route:Name}", saying "{reason:Name}"')
def step_set_aside(context, order_id, route, reason):
    record, shown = context.deliveries.set_aside_of(order_id, _local(route))
    assert (record.get("reason"), record.get("state")) == (reason, dc.OPEN), shown


@then("order {order_id:d}'s set-aside record on the route \"{route:Name}\" is {state:w}")
def step_set_aside_state(context, order_id, route, state):
    record, shown = context.deliveries.set_aside_of(order_id, _local(route))
    assert record.get("state") == state, shown


@then("order {order_id:d}'s set-aside record on the route \"{route:Name}\" is {state:w}, saying \"{reason:Name}\"")
def step_set_aside_closed_saying(context, order_id, route, state, reason):
    record, shown = context.deliveries.set_aside_of(order_id, _local(route))
    assert (record.get("state"), record.get("reason")) == (state, reason), shown


@given("order line {line_id:d} waits for order {order_id:d}")
def step_line_waits(context, line_id, order_id):
    listed = context.deliveries.waiting(dp.WAREHOUSE_LINES)
    found = [each for each in listed if str(each.get("key")) == str(line_id)]
    wanted = [(dc.WAITS_FOR_PARENT, str(order_id), dc.STILL_WAITING)]
    assert [(each.get("waits_for"), str(each.get("parent_key")), each.get("state")) for each in found] == wanted, listed


@then('order line {line_id:d} is set aside on the route "{route:Name}" as "{kind:Name}", naming order {order_id:d}')
def step_line_set_aside(context, line_id, route, kind, order_id):
    record, shown = context.deliveries.set_aside_within_a_sweep(line_id, _local(route))
    reason_kind = (record.get("reason_kind") or "").replace("_", " ")
    assert reason_kind == kind and str(order_id) in (record.get("reason") or ""), shown


@then("order line {line_id:d} has reached the warehouse")
def step_line_reached(context, line_id):
    postings = context.delivery_project.postings_of(line_id, dp.WAREHOUSE_LINES)
    assert len(postings) == 1, "the warehouse holds %r of line %d" % (postings, line_id)


# -- following a record and its id -------------------------------------------------------


@then("it shows the order as received, as sent, and the warehouse's answer \"{outcome:Name}\"")
def step_shows_received_sent_answer(context, outcome):
    order_id, followed = context.followed
    received, sent, answer = followed.get("received"), followed.get("sent"), followed.get("answer") or {}
    assert received and str(received.get("order_id")) == str(order_id), followed
    assert sent, followed
    assert answer.get("outcome") == outcome, followed


@then("the warehouse's id for order {order_id:d} is the one it gave first")
def step_id_given_first(context, order_id):
    first = context.delivery_project.first_id_given(order_id)
    shown = context.deliveries.xref(order_id)
    assert first is not None and shown == first, "the id is %r; the warehouse gave %r first" % (shown, first)


@then("the warehouse's id for order {order_id:d} is \"{dest_id:Name}\"")
def step_id_is(context, order_id, dest_id):
    shown = context.deliveries.xref(order_id)
    assert shown == dest_id, "the id is %r" % shown


# -- what the warehouse holds ---------------------------------------------------------------


@then("the warehouse holds one posting each of orders {ids:OrderIds}")
def step_one_posting_each(context, ids):
    held = context.delivery_project.keys_held()
    assert held == sorted(str(each) for each in ids), "the warehouse holds postings of %r" % held


@then("the warehouse wrote orders {ids:OrderIds} only once, before the worker was killed")
def step_written_once_before_the_kill(context, ids):
    written = {each: context.delivery_project.writes_of(each) for each in ids}
    again = {key: count for key, count in written.items() if count != 1}
    assert not again, "the warehouse wrote these other than once, so the delivery started again: %r" % again


@then("the warehouse holds no posting of orders {ids:OrderIds}")
def step_no_posting(context, ids):
    held = [key for key in context.delivery_project.keys_held() if int(key) in ids]
    assert held == [], "the warehouse still holds postings of %r" % held


@then("the warehouse holds orders {ids:OrderIds}")
@then("the warehouse holds orders {ids:OrderIds} only")
def step_holds_orders(context, ids):
    held = context.delivery_project.keys_held()
    assert held == sorted(str(each) for each in ids), "the warehouse holds %r" % held


@then("the warehouse holds one posting of order {order_id:d}, with the new amount")
def step_one_posting_new_amount(context, order_id):
    postings = context.delivery_project.postings_of(order_id)
    assert [posting.amount() for posting in postings] == [Decimal(CHANGED_AMOUNT)], postings


@then('the warehouse\'s slice "{name:Name}" holds orders {ids:OrderIds}')
def step_slice_holds(context, name, ids):
    held = context.delivery_project.keys_in_slice(name)
    assert held == sorted(str(each) for each in ids), "the slice holds %r" % held


@then('the warehouse\'s slice "{name:Name}" holds order {order_id:d}')
def step_slice_holds_one(context, name, order_id):
    held = context.delivery_project.keys_in_slice(name)
    assert held == [str(order_id)], "the slice holds %r" % held
