"""Steps of the crash-recovery capability: a server, a worker or the database killed at a named moment, started
again, and what the shop and the warehouse outside the hub then say (pages/crashes.py).

Every quoted value is a KText: text with no quote in it. The outline's four things a worker is doing are the
page object's, by their words."""

import parse
from behave import given, register_type, then, when

from pages import crash_project as cp
from pages.crashes import CHANGED, DOING, LISTED, REMOVED, KillableDatabase, RelayedDatabase


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern("|".join(DOING))
def _doing(text):
    """What a worker is doing, in the spec's words."""
    return text


@parse.with_pattern(r"\d{1,3}(,\d{3})*")
def _thousands(text):
    """A number as the spec writes it: "20,000"."""
    return int(text.replace(",", ""))


register_type(KText=_text, WorkerDoing=_doing, Thousands=_thousands)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _crashes(context):
    return context.crashes


def _seconds(minutes):
    return minutes * 60


# -- an event on its way in ---------------------------------------------------------------------


@given('the shop\'s webhook sends its orders to the hub, which delivers them to the route "warehouse"')
def step_orders(context):
    _crashes(context).declare()


@given('the hub has answered that it took the event "{event_id:KText}" with order {order_id:d}, status "{status:KText}"')
def step_event_taken(context, event_id, order_id, status):
    _crashes(context).start_workers()
    _crashes(context).hold_fetches()
    _crashes(context).order_event(event_id, order_id, status)


@when("the server and the worker are killed at once, before the order is read, and started again")
def step_all_killed_before_read(context):
    _crashes(context).kill_everything()  # what the worker may have asked the shop by now never gets an answer
    _crashes(context).start_everything_again()


@given('the server was killed while the shop sent the event "{event_id:KText}" with order {order_id:d}, status '
       '"{status:KText}", before it was kept')  # fmt: skip
def step_killed_before_kept(context, event_id, order_id, status):
    _crashes(context).killed_before_kept(event_id, order_id, status)


@given('the server was killed after it kept the event "{event_id:KText}" with order {order_id:d}, status '
       '"{status:KText}", before its answer reached the shop')  # fmt: skip
def step_killed_before_answer(context, event_id, order_id, status):
    _crashes(context).killed_before_its_answer(event_id, order_id, status)


@when('the server is started again and the shop sends the event "{event_id:KText}" again')
def step_sent_again(context, event_id):
    _crashes(context).start_everything_again()
    _crashes(context).send_unanswered_again(event_id)


@then("the hub answers the shop that it took {count:d} event")
def step_took(context, count):
    _ok(_crashes(context).taken(count))


@then("the hub answers the shop that it took no event and counted {repeated:d} repeat")
def step_took_none(context, repeated):
    _ok(_crashes(context).taken(0, repeated))


@then('within {minutes:d} minutes the warehouse holds one posting of order {order_id:d}, status "{status:KText}"')
def step_one_posting(context, minutes, order_id, status):
    _ok(_crashes(context).one_posting_of_each([order_id], _seconds(minutes), status))


# -- a worker killed ---------------------------------------------------------------------------------


@given('the orders of the shop are delivered to the route "warehouse"')
def step_orders_delivered(context):
    _crashes(context).declare(database=RelayedDatabase())


@given("two workers are running")
def step_two_workers(context):
    _crashes(context).start_workers(2)


@when("the worker that is {doing:WorkerDoing} is killed")
def step_worker_killed(context, doing):
    _crashes(context).kill_worker_that_is(doing)


@then("no work is left waiting or failed")
def step_no_work_left(context):
    _ok(_crashes(context).no_work_left())


# -- a long comparison --------------------------------------------------------------------------------


@given('the warehouse holds {listed:Thousands} orders, of which the shop has since changed {changed:Thousands} and '
       "removed {removed:Thousands} without sending an event")  # fmt: skip
def step_warehouse_holds(context, listed, changed, removed):
    assert (listed, changed, removed) == (LISTED, CHANGED, REMOVED), "the page object's comparison is of other numbers"
    _crashes(context).declare(slices=1)
    _crashes(context).warehouse_holds_the_list()


@given('the operator has said that a mass delete on "{route:KText}" is over {number:Thousands} records')
def step_mass_delete(context, route, number):
    assert route == cp.WAREHOUSE, "the comparison's route is %r, not %r" % (cp.WAREHOUSE, route)
    _crashes(context).mass_delete_over(number)


@given('a comparison of the orders has read half of them, order 1001 among them as "paid"')
def step_read_half(context):
    _crashes(context).comparison_read_half()


@given("the comparison of the orders has ended, and the warehouse has taken the first {count:Thousands} of its changes")
def step_first_taken(context, count):
    _crashes(context).comparison_sent_first_block(count)


@when("the worker reading them is killed, and the shop ships order 1001 and sends an event naming it")
def step_reader_killed(context):
    _crashes(context).kill_worker_comparing("list")


@when("the worker sending them is killed, and the shop ships order 1001 and sends an event naming it")
def step_sender_killed(context):
    _crashes(context).kill_worker_comparing("write")


@then('within {minutes:d} minutes the warehouse holds order 1001, status "shipped", and every other order as the shop '
      "has it")  # fmt: skip
def step_as_the_shop(context, minutes):
    _ok(_crashes(context).warehouse_as_the_shop(_seconds(minutes)))


@then("the warehouse holds no order the shop removed")
def step_none_removed(context):
    _ok(_crashes(context).holds_none_removed())


@then("no order reached the warehouse in an older state after a newer one")
def step_never_backwards(context):
    _ok(_crashes(context).never_backwards())


@then("no change took effect twice at the warehouse")
def step_none_twice(context):
    _ok(_crashes(context).none_twice())


# -- approvals --------------------------------------------------------------------------------------------


@given('the new price of item {item:d} waits for approval on the route "tills", because it doubled')
def step_price_waits(context, item):
    _crashes(context).declare(route=cp.TILLS)
    _crashes(context).price_waits(item)


@given("the approver has approved it, and it is not sent yet")
def step_approved_not_sent(context):
    _crashes(context).approved_and_not_sent()


@when("the server and the worker are killed at once, and started again")
def step_all_killed(context):
    _crashes(context).kill_everything()
    _crashes(context).start_everything_again()


@then("the new price of item {item:d} still waits, and the tills still have the old one")
def step_still_waits(context, item):
    _ok(_crashes(context).still_waits(item))


@then("once it is approved, within {minutes:d} minutes the tills have the new price, sent once")
def step_approved_sent_once(context, minutes):
    _crashes(context).approve()
    _ok(_crashes(context).tills_have_new_price(_seconds(minutes)))


@then("within {minutes:d} minutes the tills have the new price of item {item:d}, sent once")
def step_sent_once(context, minutes, item):
    _ok(_crashes(context).tills_have_new_price(_seconds(minutes)))


@then("nothing asks for its approval again")
def step_nothing_waits(context):
    _ok(_crashes(context).nothing_waits())


# -- the database -------------------------------------------------------------------------------------------


@given('the orders of shop 12 and shop 13 are delivered to the route "warehouse"')
def step_two_shops(context):
    _crashes(context).declare(database=KillableDatabase())
    _crashes(context).start_workers()


@given("a worker is reading order {read:d} of shop {read_shop:d} while it waits for the warehouse to answer for order "
       "{sent:d} of shop {sent_shop:d}")  # fmt: skip
def step_reading_and_sending(context, read, read_shop, sent, sent_shop):
    _crashes(context).read_and_send_at_once((sent, sent_shop), (read, read_shop))


@when("the database is killed, and started again {seconds:d} seconds later")
def step_database_killed(context, seconds):
    _crashes(context).kill_database(seconds)


@then("within {minutes:d} minutes the warehouse holds one posting each of orders {first:d} and {second:d}")
def step_one_posting_each(context, minutes, first, second):
    _ok(_crashes(context).one_posting_of_each([first, second], _seconds(minutes)))


@then("shop {_shop:d} was asked for order {read:d}, and the warehouse sent order {sent:d}, at most twice")
def step_at_most_twice(context, _shop, read, sent):
    _ok(_crashes(context).no_work_left())  # a delivery taken again after the restart has made its last try
    _ok(_crashes(context).asked_at_most(2, "fetch", read))
    _ok(_crashes(context).asked_at_most(2, "write", sent))


@given("every answer of the database takes a tenth of a second longer than usual")
def step_slow_database(context):
    _crashes(context).start_workers()
    _crashes(context).slow_database(0.1)


@when("the shop sends {count:d} orders in one request")
def step_many_orders(context, count):
    _crashes(context).send_orders(range(1001, 1001 + count))


@then("within {minutes:d} minutes the warehouse holds one posting of each of the {count:d} orders")
def step_one_of_each(context, minutes, count):
    _ok(_crashes(context).one_posting_of_each(range(1001, 1001 + count), _seconds(minutes)))
