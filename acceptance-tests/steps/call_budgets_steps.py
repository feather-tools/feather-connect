"""Steps of the call-budgets capability: the budget "shop-api" set, cleared and listed with `fcon budgets`
(pages/budget_commands.py), and the reads and deliveries of a test package calling a stub shop through
it (pages/budget_project.py, support/shop_api.py): counted, held within every limit, waiting visibly
until a window frees (the run's page: pages/run_monitoring.py), carrying on where they stopped, and
failing at once when they could never fit.

Every quoted value is a BText: text with no quote in it. The words' budget, datasets and route are
checked against the package's: "shop-api"; "orders" and "returns"; "stock"."""

import parse
from behave import given, register_type, then, when

from pages import budget_project as bp


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value: any text without a quote."""
    return text


register_type(BText=_text)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _is(given, expected, what):
    """Fails the step when the words name another one than the package's."""
    assert given == expected, "the package's %s is %r, not %r" % (what, expected, given)


def _budget(budget):
    """The words' budget, checked: the one the package names."""
    _is(budget, bp.BUDGET, "budget")
    return budget


def _route(route):
    _is(route, bp.STOCK_ROUTE, "route")


def _start_reads(context, *datasets):
    """The package's engine running, and reads of the datasets started and settled."""
    context.budget_project.run()
    context.budget_project.start_reads(*datasets)


# -- the budget's limits ------------------------------------------------------------------------


@given('the dataset "{dataset:BText}" reads through the budget "{budget:BText}"')
def step_dataset_reads_through(context, dataset, budget):
    _budget(budget)
    context.budget_project.plan(dataset)
    context.budget_project.record()


@given('"{budget:BText}" has no limits set')
def step_no_limits(context, budget):
    _budget(budget)
    context.world.screen.note("no limits set on %s: a new environment has none" % budget)


@given('"{budget:BText}" allows {calls:d} calls a day')
@when('the operator sets "{budget:BText}" to {calls:d} calls a day')
def step_allows_a_day(context, budget, calls):
    context.budgets.set(_budget(budget), {"day": calls})


@given('"{budget:BText}" allows {calls:d} calls a day, keeping {reserved:d}% for high-priority work')
def step_allows_a_day_keeping(context, budget, calls, reserved):
    context.budgets.set(_budget(budget), {"day": calls}, reserved=reserved)


@when('the operator sets "{budget:BText}" to {calls:d} calls a day, keeping {reserved:d}% for high-priority work, '
      'giving the reason "{reason:BText}"')  # fmt: skip
def step_operator_sets(context, budget, calls, reserved, reason):
    context.budgets.set(_budget(budget), {"day": calls}, reserved=reserved, reason=reason)


@given('"{budget:BText}" allows {calls:d} calls a second')
def step_allows_a_second(context, budget, calls):
    context.budgets.set(_budget(budget), {"second": calls})


@given('"{budget:BText}" allows {per_second:d} calls a second and {per_day:d} a day')
def step_allows_a_second_and_a_day(context, budget, per_second, per_day):
    context.budgets.set(_budget(budget), {"second": per_second, "day": per_day})


@given('"{budget:BText}" allows {calls:d} calls a day and {used:d} have been used today')
def step_allows_and_used(context, budget, calls, used):
    context.budgets.set(_budget(budget), {"day": calls})
    context.budget_project.plan(bp.RETURNS, calls=used)
    context.budget_project.run()
    context.budget_project.use_up(used)


@then('the list of budgets shows "{budget:BText}" with {calls:d} calls a day, {reserved:d}% reserved and '
      "{used:d} used today")  # fmt: skip
def step_listed_with_limit(context, budget, calls, reserved, used):
    _ok(context.budgets.shows_limit(budget, "day", calls, reserved, used))


@then('the list of budgets shows "{budget:BText}" with {used:d} used today')
def step_listed_used(context, budget, used):
    _ok(context.budgets.shows_used_today(budget, used))


@then('the audit log records the change, by the operator, with the reason "{reason:BText}"')
def step_change_audited(context, reason):
    _is(reason, context.budgets.last_set[3], "reason of the latest change")
    _ok(context.budgets.last_change_audited())


# -- what the package's code does ---------------------------------------------------------------


@given('the dataset "{first:BText}" and the dataset "{second:BText}" both read through "{budget:BText}", '
       "{calls:d} calls each")  # fmt: skip
def step_both_read_through(context, first, second, budget, calls):
    _budget(budget)
    context.budget_project.plan(first, calls=calls)
    context.budget_project.plan(second, calls=calls)


@given('the dataset "{dataset:BText}" reads {pages:d} pages of orders, one call a page and two calls for each '
       "page's details")  # fmt: skip
def step_reads_pages(context, dataset, pages):
    context.budget_project.plan(dataset, pages=pages, details=2)


@given('the route "{route:BText}" writes through "{budget:BText}" at normal priority, {calls:d} calls a delivery')
def step_route_writes_normal(context, route, budget, calls):
    _route(route)
    _budget(budget)
    context.budget_project.send_stock_changes(calls)  # one call a change; normal unless made high


@given('the route "{route:BText}" writes {count:d} stock changes through "{budget:BText}", one call each')
def step_route_writes_changes(context, route, count, budget):
    _route(route)
    _budget(budget)
    context.budget_project.send_stock_changes(count)


@given('the flow reading "{dataset:BText}" is high priority, {calls:d} calls a read through "{budget:BText}"')
def step_flow_high_priority(context, dataset, calls, budget):
    _budget(budget)
    context.budget_project.plan(dataset, calls=calls)
    context.budget_project.make_high_priority(dataset)


@given('the source of "{dataset:BText}" makes one call it counts as {cost:d} calls')
def step_source_heavy_call(context, dataset, cost):
    context.budget_project.plan(dataset, calls=1, cost=cost)


# -- reads and deliveries -----------------------------------------------------------------------


@when('the read of "{dataset:BText}" runs')
@when('the read of "{dataset:BText}" is started')
def step_read_runs(context, dataset):
    _start_reads(context, dataset)


@when('the read of "{dataset:BText}" runs, making {calls:d} calls')
@when('the read of "{dataset:BText}" runs, needing {calls:d} calls')
def step_read_runs_making(context, dataset, calls):
    context.budget_project.plan(dataset, calls=calls)
    _start_reads(context, dataset)


@when("two workers read both datasets at once")
def step_two_workers_read(context):
    context.budget_project.two_workers()
    _start_reads(context, *bp.READ_DATASETS)


@given('the read of "{dataset:BText}" is waiting for "{budget:BText}", which allows {calls:d} calls a day, all used')
def step_read_waiting(context, dataset, budget, calls):
    step_allows_and_used(context, budget, calls, calls)
    _start_reads(context, dataset)
    _ok(context.budget_project.waits_until_midnight(context.budget_project.last_read(dataset), budget))


@when('the delivery to "{route:BText}" runs')
def step_delivery_runs(context, route):
    _route(route)
    context.budget_project.run()
    context.budget_project.run_delivery()


@when('the delivery to "{route:BText}" runs and, once it is waiting, the read of "{dataset:BText}" is started')
def step_delivery_then_read(context, route, dataset):
    step_delivery_runs(context, route)
    _ok(context.budget_project.delivery_waits_until_midnight(bp.BUDGET))
    _start_reads(context, dataset)


@given('the dataset "{dataset:BText}" is told of changes by events that only name the order, and reads each through '
       '"{budget:BText}"')  # fmt: skip
def step_arrivals_told_by_events(context, dataset, budget):
    _is(dataset, bp.ARRIVALS, "dataset")
    _budget(budget)
    context.budget_project.read_arrivals()


@given('the read of "{dataset:BText}" needs {calls:d} calls through "{budget:BText}", and is waiting for it after '
       "{made:d} calls")  # fmt: skip
def step_read_waits_after(context, dataset, calls, budget, made):
    _budget(budget)
    context.budget_project.plan(dataset, calls=calls)
    _start_reads(context, dataset)
    _ok(context.budget_project.waits_until_midnight(context.budget_project.last_read(dataset), budget))
    calls_made = context.budget_project.calls_of(dataset)
    assert len(calls_made) == made, "the read made %d calls, not %d" % (len(calls_made), made)


@when('an event names order {order:d} of "{dataset:BText}"')
def step_event_names_arrival(context, order, dataset):
    _is(dataset, bp.ARRIVALS, "dataset")
    context.budget_project.tell_of_arrival(order)


@then('the dataset "{dataset:BText}" comes to hold order {order:d}')
def step_arrival_held(context, dataset, order):
    _is(dataset, bp.ARRIVALS, "dataset")
    context.budget_project.holds_arrival(order)


# -- what the work came to ----------------------------------------------------------------------


@then("the read ends done")
def step_read_done(context):
    _ok(context.budget_project.ended_done(context.budget_project.last_read()))


@then('the read of "{dataset:BText}" runs again and ends done')
def step_read_again_done(context, dataset):
    _ok(context.budget_project.ended_done(context.budget_project.last_read(dataset)))


@then('the read of "{dataset:BText}" ends done, having made {calls:d} calls')
def step_read_done_making(context, dataset, calls):
    _ok(context.budget_project.ended_done(context.budget_project.last_read(dataset)))
    made = context.budget_project.calls_of(dataset)
    assert len(made) == calls, "the read of %s made %d calls, not %d: %r" % (dataset, len(made), calls, made)


@then("the read ends done, with each page's orders read once")
def step_read_done_pages_once(context):
    _ok(context.budget_project.ended_done(context.budget_project.last_read(bp.ORDERS)))
    _ok(context.budget_project.pages_read_once(bp.ORDERS))


@then('the read is waiting for "{budget:BText}" until 00:00 UTC')
def step_read_waiting_until_midnight(context, budget):
    _ok(context.budget_project.waits_until_midnight(context.budget_project.last_read(), budget))


@then('every read still short of its calls is waiting for "{budget:BText}" until 00:00 UTC')
def step_short_reads_waiting(context, budget):
    _ok(context.budget_project.short_reads_wait_until_midnight(budget))


@then('the run\'s page shows the read waiting for budget "{budget:BText}" until 00:00 UTC')
def step_run_page_waiting(context, budget):
    task_id = context.budget_project.last_read()
    context.run_monitoring.open_run(context.budget_project.run_of(task_id))
    shown = context.run_monitoring.budget_waits("read")
    assert shown == [(budget, bp.MIDNIGHT)], "the run's reads show %r waiting, not %s until %s, at %s" % (
        shown, budget, bp.MIDNIGHT, context.run_monitoring.where())  # fmt: skip


@then("the read has spent none of its tries")
def step_no_tries_spent(context):
    _ok(context.budget_project.spent_no_tries(context.budget_project.last_read()))


@then('the read fails at its first try, saying one call counts as {cost:d} and "{budget:BText}" allows {limit:d} '
      "a second")  # fmt: skip
def step_fails_for_one_call(context, cost, budget, limit):
    task_id = context.budget_project.last_read()
    _ok(context.budget_project.failed_for_one_call(task_id, cost, budget, limit, "second"))


@then('the delivery to "{route:BText}" made {calls:d} calls and is waiting for "{budget:BText}" until 00:00 UTC')
def step_delivery_waiting(context, route, calls, budget):
    _route(route)
    made = context.budget_project.stock_calls()
    assert len(made) == calls, "the delivery made %d calls, not %d: %r" % (len(made), calls, made)
    _ok(context.budget_project.delivery_waits_until_midnight(budget))


@then("the delivery ends done")
def step_delivery_done(context):
    _ok(context.budget_project.delivery_applied())


@then('the delivery\'s log says it was split to fit budget "{budget:BText}": {calls:d} calls per {length:w}, '
      "in {blocks:d} blocks")  # fmt: skip
def step_delivery_split(context, budget, calls, length, blocks):
    _ok(context.budget_project.delivery_said_split(budget, calls, length, blocks))


# -- what the shop got --------------------------------------------------------------------------


def _calls_in_all(context, calls, most=None):
    """Fails unless the shop got `calls` calls in all, and never more than `most` in one second when given."""
    shop = context.budget_project.shop
    got = shop.calls()
    assert len(got) == calls, "the shop got %d calls, not %d: %r" % (len(got), calls, got)
    if most is not None:
        busiest = shop.most_in_one_second()
        assert busiest <= most, "the shop got %d calls in one second, more than %d: %r" % (busiest, most, got)


@then("the shop has answered {calls:d} calls today")
@then("the shop has answered {calls:d} calls today, not one more")
def step_shop_answered(context, calls):
    _calls_in_all(context, calls)


@then("the shop has answered {calls:d} calls today, never more than {most:d} in one second")
@then("the shop is called {calls:d} times in all, never more than {most:d} in one second")
def step_shop_answered_within(context, calls, most):
    _calls_in_all(context, calls, most)


@then("the shop received each of the {count:d} stock changes once, never more than {most:d} in one second")
def step_stock_changes_once(context, count, most):
    _is(count, context.budget_project.stock_changes, "number of stock changes")
    _ok(context.budget_project.stock_changes_applied_once())
    busiest = context.budget_project.shop.most_in_one_second()
    assert busiest <= most, "the shop got %d calls in one second, more than %d: %r" % (
        busiest, most, context.budget_project.stock_calls())  # fmt: skip


@then("the shop was not called")
def step_shop_not_called(context):
    _calls_in_all(context, 0)
