"""Steps of the http-connector capability: a shop's web API (support/json_shop.py) read and written by the
flow package "shop-flows" through the built-in connector for JSON web APIs (pages/http_project.py).

Shared step texts, defined once elsewhere and handed to the same page object when the scenario speaks
of this project: 'the dataset "orders" holds the orders ... and ...', '... holds order ... only', 'an
event names order ...' and 'the flow reads the dataset "orders"' (postgres_connector_steps.py), 'the
operator tests the connection "shop-api"' (connections_steps.py) and 'the developer checks the
project' (project_commands_steps.py), which runs in the folder a step here writes. A side the words
don't speak of has no sign-in.

Every quoted value is an HText: text with no quote in it. How the pages follow is an HWay, how a repeat
does no harm an HRepeat, both as the words name them; a time of day is an HClock, an amount an HMoney;
what the shop's address answers a test an HAnswer, what the test's line says an HOutcome."""

from datetime import datetime
from decimal import Decimal

import parse
from behave import given, register_type, then, when

from pages import connection_commands as cc
from pages import http_project as hp
from pages.workers import TRIES_TO_FAIL
from support import json_shop as shop_api
from support import stack

FIRST_ORDER, MANY_ORDERS = 1001, 250
BROKEN_PAGE = 3
WITH_NOT_FOUND, KEY_IS_WRONG, NOTHING = 'with "not found"', "that the key is wrong", "nothing at all"
REACHED = "it was reached"
FAILS_SAYING = {"it failed, because the key was refused": "refused the API key",
                "it failed, because it could not be reached": "could not be reached"}  # fmt: skip


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


@parse.with_pattern("|".join(hp.WAYS))
def _way(text):
    """How pages follow, as the words name it."""
    return text


@parse.with_pattern("|".join(hp.REPEATS))
def _repeat(text):
    """How a repeat does no harm, as the words name it: the calls and the way, in the flow's code."""
    return hp.REPEATS[text]


@parse.with_pattern(r"\d{2}:\d{2}")
def _clock(text):
    """A time of day on the scenarios' day: 09:50."""
    return text


@parse.with_pattern(r"\d+(?:\.\d{2})?")
def _money(text):
    """An amount, as the words give it: 135.00."""
    return Decimal(text)


@parse.with_pattern("|".join((WITH_NOT_FOUND, KEY_IS_WRONG, NOTHING)))
def _answer(text):
    """What the shop's address answers, as the words name it."""
    return text


@parse.with_pattern("|".join((REACHED, *FAILS_SAYING)))
def _outcome(text):
    """What a side's line of a test says, as the words name it."""
    return text


register_type(HText=_text, HWay=_way, HRepeat=_repeat, HClock=_clock, HMoney=_money, HAnswer=_answer,
              HOutcome=_outcome)  # fmt: skip


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given_, expected, what):
    """Fails the step when the words name another one than the suite's."""
    assert given_ == expected, "the suite's %s is %r, not %r" % (what, expected, given_)


def _orders(dataset):
    """Checks the dataset the words name is the suite's."""
    _is(dataset, hp.ORDERS, "dataset")


def _shop_holds(context, *numbers):
    """The shop holds orders of those numbers."""
    context.http_project.shop.holds_orders(*(shop_api.order(number) for number in numbers))


def _many_orders(context, count, way):
    """The shop holds `count` orders, from 1001 up, its pages following by `way` (support/json_shop.WAYS)."""
    _shop_holds(context, *range(FIRST_ORDER, FIRST_ORDER + count))
    context.http_project.shop.pages_by(way)


def _price(sku, price):
    """A price as the hub holds it."""
    return {shop_api.SKU: sku, shop_api.PRICE: price}


# -- where the records are ---------------------------------------------------------------------


@given("the shop's API answers \"{path:HText}\" with the orders {first:d} and {second:d} as the list \"{field:HText}\" "
       'inside "{outer:HText}"')  # fmt: skip
def step_answers_nested(context, path, first, second, field, outer):
    _is((path, '"%s.%s"' % (outer, field)), (shop_api.ORDERS_PATH, hp.NESTED), "path and place")
    _shop_holds(context, first, second)


@when('the developer declares the dataset "{dataset:HText}" reading "{path:HText}" through "{name:HText}", its records '
      'at "{place:HText}", keyed by "{key:HText}", and the flow reads it')  # fmt: skip
def step_declares_and_reads(context, dataset, path, name, place, key):
    _orders(dataset)
    _is(name, hp.CONNECTION, "connection")
    context.http_project.declare_orders(path='"%s"' % path, records='"%s"' % place, key='"%s"' % key)
    context.http_project.run_to_end()


@given("the shop's API has order {paid:d} paid and order {waiting:d} waiting for payment, and answers \"{path:HText}\" "
       'with the orders of the "{param:HText}" it is asked for')  # fmt: skip
def step_paid_and_waiting(context, paid, waiting, path, param):
    _is((path, param), (shop_api.ORDERS_PATH, shop_api.STATUS_PARAM), "path and parameter")
    context.http_project.shop.holds_orders(shop_api.order(paid, status=shop_api.PAID),
                                           shop_api.order(waiting, status=shop_api.WAITING_FOR_PAYMENT))  # fmt: skip


@when('the developer declares the dataset "{dataset:HText}" reading "{path:HText}" with the "{param:HText}" '
      '"{value:HText}", and the flow reads it')  # fmt: skip
def step_declares_with_param(context, dataset, path, param, value):
    _orders(dataset)
    context.http_project.declare_orders(path='"%s"' % path, params='{"%s": "%s"}' % (param, value))
    context.http_project.run_to_end()


@given("the shop's API answers \"{path:HText}\" with the orders {first:d} and {second:d} each under its number, not in "
       "a list")  # fmt: skip
def step_answers_by_number(context, path, first, second):
    _is(path, shop_api.ORDERS_PATH, "path")
    _shop_holds(context, first, second)
    context.http_project.shop.by_number = True


@when('the flow, which gives a function that finds them, reads the dataset "{dataset:HText}"')
def step_reads_with_function(context, dataset):
    _orders(dataset)
    context.http_project.declare_orders(records="orders_by_number")
    context.http_project.run_to_end()


@given('the dataset "{dataset:HText}" holds the orders {first:d} and {second:d}, and now looks for its records at '
       '"{place:HText}"')  # fmt: skip
def step_wrong_place(context, dataset, first, second, place):
    _orders(dataset)
    project = context.http_project
    project.declare_orders()
    project.read_while_shop_holds(first, second)
    project.declare_orders(records='"%s"' % place)
    project.record_new_version()


@when("the flow reads it")
def step_flow_reads_it(context):
    context.http_project.run_to_end()


@then('the read fails, saying the answer of "{path:HText}" has no list at "{place:HText}"')
def step_fails_no_list(context, path, place):
    _ok(context.http_project.read_failed_saying(hp.NO_LIST % (path, place)))


# -- pages ---------------------------------------------------------------------------------------


@given("the shop's API holds {count:d} orders and gives {size:d} at a time, its pages following by {way:HWay}")
def step_pages_follow_by(context, count, size, way):
    _is(size, shop_api.PAGE_SIZE, "shop's page")
    _many_orders(context, count, hp.WAYS[way][0])


@when('the flow, which names {way:HWay}, reads the dataset "{dataset:HText}"')
def step_reads_naming_way(context, way, dataset):
    _orders(dataset)
    context.http_project.declare_orders(pages=hp.WAYS[way][1])
    context.http_project.run_to_end()


@then('the dataset "{dataset:HText}" holds {count:d} orders')
def step_holds_count(context, dataset, count):
    held = context.http_project.order_ids_stored(dataset)
    assert len(held) == count, "the dataset holds %d orders, from %r to %r" % (len(held), held[:1], held[-1:])


@given("the shop's API holds {count:d} orders, gives {size:d} at a time and names the next page in its answer's "
       '"{header:HText}" header')  # fmt: skip
def step_names_next_in_header(context, count, size, header):
    _is((size, header), (shop_api.PAGE_SIZE, "Link"), "shop's page and header")
    _many_orders(context, count, shop_api.BY_LINK)


@given('the dataset "{dataset:HText}" holds the orders {first:d} and {second:d}, and names no way its pages follow')
def step_names_no_way(context, dataset, first, second):
    _orders(dataset)
    context.http_project.declare_orders()
    context.http_project.read_while_shop_holds(first, second)


@then("the read fails, saying the answer has more pages and the flow names no way they follow")
def step_fails_more_pages(context):
    _ok(context.http_project.read_failed_saying(hp.MORE_PAGES % shop_api.ORDERS_PATH))


@given('the dataset "{dataset:HText}" holds {count:d} orders, order {number:d} with the total {total:d}')
def step_holds_many(context, dataset, count, number, total):
    _orders(dataset)
    project = context.http_project
    way, code = hp.WAYS["a page number"]
    _many_orders(context, count, way)
    project.shop.holds_orders(shop_api.order(number, total=total))
    project.declare_orders(pages=code)
    project.run()


@given("the shop has changed order {number:d}, on the first page, to the total {total:d}, and the third page answers "
       "with an error, however often it is asked")  # fmt: skip
def step_third_page_broken(context, number, total):
    project = context.http_project
    project.shop.holds_orders(shop_api.order(number, total=total))
    project.shop.broken_page = BROKEN_PAGE


@then("the read fails, naming the page and the shop's status")
def step_fails_naming_page(context):
    says = hp.PAGE_ANSWERED % (BROKEN_PAGE, shop_api.ORDERS_PATH, shop_api.BROKEN_STATUS)
    _ok(context.http_project.read_failed_after_its_tries(says))
    broken = [call for call in context.http_project.shop.list_calls() if call.status == shop_api.BROKEN_STATUS]
    assert len(broken) == TRIES_TO_FAIL, "the broken page was asked for %d times, not %d" % (len(broken), TRIES_TO_FAIL)


@then('the dataset "{dataset:HText}" still holds order {number:d} with the total {total:d}')
def step_still_holds_total(context, dataset, number, total):
    _orders(dataset)
    project = context.http_project
    assert project.holds_order(number, total), "the dataset holds %r" % project.orders_held().get(number)


@given("the shop's API answers each page of its orders with the same cursor")
def step_same_cursor(context):
    way, code = hp.WAYS["a cursor in the answer"]
    _many_orders(context, MANY_ORDERS, way)
    context.http_project.shop.stuck = True
    context.http_project.declare_orders(pages=code)


@then("the read fails, saying the cursor came back a second time")
def step_fails_cursor_twice(context):
    _ok(context.http_project.read_failed_saying(hp.CURSOR_TWICE))


@then("the shop's API was asked for no more than {count:d} pages")
def step_asked_no_more_than(context, count):
    calls = context.http_project.shop.list_calls()
    assert 0 < len(calls) <= count, "the shop was asked for %d pages: %r" % (len(calls), calls)


# -- what changed --------------------------------------------------------------------------------


@given('the dataset "{dataset:HText}" names the parameter "{param:HText}" and the field "{field:HText}", with a '
       "look-back of {minutes:d} minutes, and its last read stopped at orders changed at {at:HClock}")  # fmt: skip
def step_last_read_stopped(context, dataset, param, field, minutes, at):
    _orders(dataset)
    _is((param, field), (hp.CHANGED_PARAM, hp.CHANGED_FIELD), "parameter and field")
    project = context.http_project
    project.shop.holds_orders(hp.changed_at(1001, at), hp.changed_at(1002, "09:30"))
    project.declare_changed_since(minutes)
    project.run()


@given("order {number:d} was changed at {at:HClock}")
def step_order_changed_at(context, number, at):
    context.http_project.shop.holds_orders(hp.changed_at(number, at, total=60))


@then("the shop's API was asked for orders changed since {at:HClock}")
def step_asked_since(context, at):
    asked = context.http_project.shop.list_calls()[-1].params.get(hp.CHANGED_PARAM)
    assert asked and datetime.fromisoformat(asked) == hp.clock(at), "the shop was asked for orders since %r" % asked


@then('the new version of "{dataset:HText}" changes order {number:d} only')
def step_changes_only(context, dataset, number):
    _orders(dataset)
    changed = [record for version in context.http_project.new_versions() for record in version.records]
    assert changed == [(str(number), "changed")], "the new version holds %r" % changed


# -- one record, a mark, and a record missing from the list ------------------------------------------


@given('the dataset "{dataset:HText}" holds order {number:d}, is told of changes by events that only name the order, '
       'and fetches one at "{path:HText}" and its id')  # fmt: skip
def step_holds_and_fetches(context, dataset, number, path):
    _orders(dataset)
    project = context.http_project
    _shop_holds(context, number)
    project.declare_orders(by_events=True, one='"%s{key}"' % path)
    project.tell_of(number)
    _ok(project.comes_to_hold(number))


@given('the dataset "{dataset:HText}" holds the orders {first:d} and {second:d}, is told of changes by events that only '
       "name the order, and fetches one at a path the shop's API doesn't have")  # fmt: skip
def step_holds_and_fetches_wrongly(context, dataset, first, second):
    _orders(dataset)
    project = context.http_project
    _shop_holds(context, first, second)
    project.declare_orders(by_events=True, one='"%s"' % hp.ONE_ORDER)
    for number in (first, second):
        project.tell_of(number)
        _ok(project.comes_to_hold(number))
    project.declare_orders(one='"%s"' % hp.MISTYPED_ONE)
    project.record_new_version()


@given('the dataset "{dataset:HText}" fetches one order at a path the shop\'s API doesn\'t have, and the shop\'s list '
       "gives order {number:d}")  # fmt: skip
def step_fetches_at_mistyped_path(context, dataset, number):
    _orders(dataset)
    _shop_holds(context, number)
    context.http_project.declare_orders(one='"%s"' % hp.MISTYPED_ONE)


@given('the dataset "{dataset:HText}" reads the whole list, fetches one at "{path:HText}" and its id, and holds the '
       "orders {first:d}, {second:d} and {third:d}")  # fmt: skip
def step_reads_whole_list_and_fetches(context, dataset, path, first, second, third):
    _orders(dataset)
    project = context.http_project
    _shop_holds(context, first, second, third)
    project.declare_orders(one='"%s{key}"' % path)
    _ok(project.run_well())


@given("the shop's list no longer gives order {number:d}, though its path still finds it")
def step_unlisted(context, number):
    context.http_project.shop.unlisted.add(number)


@then("the shop's API was asked for the orders {first:d} and {second:d} by their path")
def step_asked_by_path(context, first, second):
    shop = context.http_project.shop
    for number in (first, second):
        asked = shop.calls("GET", hp.ONE_ORDER.replace("{key}", str(number)))
        assert asked, "the shop's API was never asked for order %d by its path" % number


@given("a worker hosts the flow package, and an operator is signed in to the dashboard")
def step_worker_and_operator(context):
    context.http_project.worker_hosting()
    context.dashboard.sign_in_operator()


@then("the page then shows the last test as failed, saying fetching record {number:d} by its path answered not found")
def step_last_test_path_not_found(context, number):
    words = hp.FETCHED_NOT_FOUND % number
    _ok(context.connection_page.last_test_problem(failed_saying=words))


@given("the shop's API answers order {number:d} with \"not found\"")
def step_order_not_found(context, number):
    del context.http_project.shop.orders[number]


@given("the shop's API answers order {number:d} with an error")
def step_order_unreadable(context, number):
    context.http_project.shop.unreadable.add(number)


@when("an event names order {number:d}, and its fetch has failed")
def step_event_fetch_failed(context, number):
    project = context.http_project
    project.latest_order_named = number
    project.tell_of(number)
    _ok(project.fetch_has_failed())


@then("the fetch says that the path for one order finds none")
def step_fetch_finds_none(context):
    project = context.http_project
    named = project.latest_order_named
    _ok(project.set_aside_saying(str(named), hp.PATH_FINDS_NONE % hp.MISTYPED_ONE))
    asked = [call.status for call in project.shop.calls("GET", hp.MISTYPED_ONE.replace("{key}", str(named)))]
    assert asked and set(asked) == {404}, "the mistyped path was asked and answered %r" % asked


@then("the event waits to be tried again")
def step_event_waits(context):
    _ok(context.http_project.latest_event_waits())


@then('the dataset "{dataset:HText}" no longer holds order {number:d}')
def step_no_longer_holds(context, dataset, number):
    _orders(dataset)
    project = context.http_project
    _ok(project.no_longer_holds(number))
    deleted = [key for version in project.versions() for key, how in version.records if how == "deleted"]
    assert deleted == [str(number)], "the dataset's versions delete the orders %r" % deleted


@then('the dataset "{dataset:HText}" still holds order {number:d}')
def step_still_holds(context, dataset, number):
    _orders(dataset)
    assert context.http_project.holds_order(number), "the dataset holds %r" % context.http_project.orders_held()


@given('the flow names the "{field:HText}" "{value:HText}" as the mark of a deleted order, and the dataset '
       '"{dataset:HText}" holds order {number:d}')  # fmt: skip
def step_names_mark(context, field, value, dataset, number):
    _orders(dataset)
    _is((field, value), (shop_api.STATUS, shop_api.ARCHIVED), "mark")
    project = context.http_project
    _shop_holds(context, 1001, number)
    project.declare_orders(deleted='http.Marked("%s", "%s")' % (field, value))
    project.run()


@when('the shop archives order {number:d} and the flow reads the dataset "{dataset:HText}"')
def step_shop_archives(context, number, dataset):
    _orders(dataset)
    project = context.http_project
    project.shop.holds_orders(shop_api.order(number, status=shop_api.ARCHIVED))
    _ok(project.run_well())


@given('the dataset "{dataset:HText}" reads the whole list, and holds the orders {first:d} and {second:d}')
def step_reads_whole_list(context, dataset, first, second):
    _orders(dataset)
    _shop_holds(context, first, second)
    context.http_project.declare_orders()
    context.http_project.run()


@when("the shop's list gives only order {number:d} and the flow reads it")
def step_list_gives_only(context, number):
    project = context.http_project
    for other in [each for each in project.shop.orders if each != number]:
        del project.shop.orders[other]
    asked = len(project.shop.list_calls())
    _ok(project.run_well())
    assert len(project.shop.list_calls()) > asked, "the flow never asked the shop for its list again"


@then('the dataset "{dataset:HText}" still holds the orders {first:d} and {second:d}')
def step_still_holds_both(context, dataset, first, second):
    _orders(dataset)
    held = sorted(context.http_project.orders_held())  # the latest read may be one that failed
    assert held == [first, second], "the dataset holds the orders %r" % held


@given('a flow project whose dataset "{dataset:HText}" reads the whole list and names no path for one order')
def step_project_without_one(context, dataset):
    _orders(dataset)
    context.http_project.declare_orders()
    context.project_commands.folder = context.http_project.write_for_check()


@then("the check passes with a warning that orders missing from the list are never deleted, and how to give a path for "
      "one order")  # fmt: skip
def step_check_warns(context):
    _ok(context.project_commands.exited(0))
    _ok(context.project_commands.says(hp.CHECK_PASSES, hp.MISSING_KEPT, "never deleted", "one="))


# -- writing ------------------------------------------------------------------------------------------


@given('the route "{route:HText}" writes prices through "{name:HText}", with a call that sets the price of a '
       '"{key:HText}" by its id and a call that deletes it')  # fmt: skip
def step_route_sets_prices(context, route, name, key):
    _is((route, name, key), (hp.PRICES_ROUTE, hp.CONNECTION, shop_api.SKU), "route")
    context.http_project.declare_prices_route()


@when('the route delivers a new price {first:HMoney} for "{sku:HText}", then {second:HMoney} for it, then its delete')
def step_delivers_price_twice_then_delete(context, first, sku, second):
    project = context.http_project
    project.deliver(_price(sku, first))
    project.deliver(_price(sku, second))
    project.deliver()


@then("the shop's API was sent the price {first:HMoney}, the price {second:HMoney} and the delete of \"{sku:HText}\", "
      "one call each")  # fmt: skip
def step_sent_prices_and_delete(context, first, second, sku):
    path = "%s/%s" % (shop_api.PRICES_PATH, sku)
    calls = context.http_project.shop.calls(under=shop_api.PRICES_PATH)
    sent = [(call.method, call.path, Decimal(str(call.body[shop_api.PRICE])) if call.method == "PUT" else None)
            for call in calls]  # fmt: skip
    wanted = [("PUT", path, first), ("PUT", path, second), ("DELETE", path, None)]
    assert sent == wanted, "the shop was sent %r, not %r" % (sent, wanted)


@given('the route "{route:HText}" writes orders through "{name:HText}", with a call to create one, a call to update '
       "one, and an idempotency key for a repeat")  # fmt: skip
def step_route_creates_and_updates(context, route, name):
    _is((route, name), (hp.ORDERS_ROUTE, hp.CONNECTION), "route")
    context.http_project.declare_orders_route(create=hp.CREATE_ORDER, update=hp.UPDATE_ORDER, repeat=hp.SAME_KEY)


@when("the route delivers order {number:d} as new, then its total changed to {total:d}")
def step_delivers_new_then_changed(context, number, total):
    project = context.http_project
    project.deliver({shop_api.ID: number, shop_api.TOTAL: total - 10})
    project.deliver({shop_api.ID: number, shop_api.TOTAL: total})


@then("the shop's API created order {number:d} once, then updated it to the total {total:d}")
def step_created_then_updated(context, number, total):
    shop = context.http_project.shop
    methods = [call.method for call in shop.calls(under=shop_api.ORDERS_PATH)]
    assert methods == ["POST", "PATCH"], "the shop was called %r" % methods
    totals = [Decimal(str(order[shop_api.TOTAL])) for order in shop.orders_numbered(number)]
    assert totals == [total], "the shop holds order %d with the totals %r" % (number, totals)


@given('the route "{route:HText}" writes orders through "{name:HText}", and says a repeat does no harm by '
       "{repeat:HRepeat}")  # fmt: skip
def step_route_repeats_by(context, route, name, repeat):
    _is((route, name), (hp.ORDERS_ROUTE, hp.CONNECTION), "route")
    context.http_project.declare_orders_route(**repeat)


@given("the shop's API takes order {number:d} but its answer is lost")
def step_answer_lost(context, number):
    assert not context.http_project.shop.orders_numbered(number), "the shop holds order %d already" % number
    context.http_project.shop.loses_next_answer = True


@when("the route delivers order {number:d} and tries again")
def step_delivers_and_tries_again(context, number):
    project = context.http_project
    project.deliver({shop_api.ID: number, shop_api.TOTAL: 50})
    calls = project.shop.calls(under=shop_api.ORDERS_PATH)
    assert not project.shop.loses_next_answer and len(calls) > 1, "the route did not try again: %r" % calls
    _ok(project.none_set_aside())


@then("the shop holds order {number:d} once")
def step_shop_holds_once(context, number):
    shop = context.http_project.shop
    held = shop.orders_numbered(number)
    assert len(held) == 1, "the shop holds %r after the calls %r" % (held, shop.calls())


# -- a route that can't repeat safely ------------------------------------------------------------------------


@given('a route that writes orders through "{name:HText}" and says nothing of repeats')
def step_route_without_repeat(context, name):
    _is(name, hp.CONNECTION, "connection")
    context.http_project.declare_orders_route(create=hp.CREATE_ORDER)
    context.project_commands.folder = context.http_project.write_for_check()


@given('a route that writes orders through "{name:HText}" with a call to create one, and says a repeat does no harm by '
       "setting it by its id")  # fmt: skip
def step_route_create_set_by_id(context, name):
    _is(name, hp.CONNECTION, "connection")
    context.http_project.declare_orders_route(create=hp.CREATE_ORDER, repeat=hp.SET_BY_ID)
    context.project_commands.folder = context.http_project.write_for_check()


@then("the check fails, saying a repeated call could create the order twice and which ways prevent it")
def step_check_fails_no_repeat(context):
    _ok(context.project_commands.exited(1))
    _ok(context.project_commands.says(hp.CHECK_FAILS, hp.NEEDS_REPEAT, "twice", "SetById", *hp.KEEPS_CREATES_SAFE))


@then("the check fails, saying a create sent twice could make two orders and which ways prevent it")
def step_check_fails_create_by_id(context):
    _ok(context.project_commands.exited(1))
    _ok(context.project_commands.says(hp.CHECK_FAILS, hp.NOT_FOR_CREATE, "twice", *hp.KEEPS_CREATES_SAFE))


# -- a refusal, and a busy shop -----------------------------------------------------------------------------


@given("the shop's API refuses a price of {refused:d} with \"{message:HText}\"")
def step_refuses_price(context, refused, message):
    context.http_project.shop.refuses_price = lambda price, _headers: message if price == refused else None


@given("the shop's API answers the first call for a price that it is busy")
def step_busy_once(context):
    context.http_project.shop.busy_calls = 1


@when('the route "{route:HText}" delivers {first:HMoney} for "{sku:HText}" and {second:HMoney} for "{other:HText}"')
def step_delivers_two_prices(context, route, first, sku, second, other):  # noqa: PLR0913 - the words' two prices
    _is(route, hp.PRICES_ROUTE, "route")
    context.http_project.declare_prices_route()
    context.http_project.deliver(_price(sku, first), _price(other, second))


@when('the route "{route:HText}" delivers {price:HMoney} for "{sku:HText}"')
def step_delivers_price(context, route, price, sku):
    _is(route, hp.PRICES_ROUTE, "route")
    context.http_project.declare_prices_route()
    context.http_project.deliver(_price(sku, price))


@then("the shop's API holds {price:HMoney} for \"{sku:HText}\"")
def step_shop_holds_price(context, price, sku):
    held = context.http_project.shop.prices
    assert held.get(sku) == price, "the shop holds the prices %r" % held


@then('the price of "{sku:HText}" is set aside, saying "{message:HText}"')
def step_price_set_aside(context, sku, message):
    _ok(context.http_project.set_aside_saying(sku, message))


@then("no price is set aside")
def step_none_set_aside(context):
    _ok(context.http_project.none_set_aside())


# -- testing the connection ------------------------------------------------------------------------------------


@given('the operator has chosen an API key for the read side of "{name:HText}", and the shop\'s address answers '
       "{answer:HAnswer}")  # fmt: skip
def step_address_answers(context, name, answer):
    _is(name, hp.CONNECTION, "connection")
    project = context.http_project
    project.shop_takes(hp.API_KEY)
    if answer == WITH_NOT_FOUND:
        project.shop.base_answers = 404
    address = "http://127.0.0.1:%d" % stack.free_port() if answer == NOTHING else None
    project.choose(hp.READ, hp.API_KEY, address=address, key=hp.REFUSED_KEY if answer == KEY_IS_WRONG else hp.SHOP_KEY)


@then("the line for the read side says {outcome:HOutcome}")
def step_line_says(context, outcome):
    commands = context.connections
    part = commands.side_part(hp.READ)
    if outcome == REACHED:
        _ok(commands.line_outcome(part, cc.LINE_OK))
        got = context.http_project.shop.calls_holding(hp.SHOP_KEY)
        assert got, "the test says it reached the shop, which got no call signed in with its key"
    else:
        _ok(commands.line_failed_saying(part, FAILS_SAYING[outcome]))
