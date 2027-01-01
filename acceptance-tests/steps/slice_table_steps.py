"""Steps of the slice table (#94), in the flow-library, running-work and
deliveries capabilities: a package whose table lists the stores, recorded; its
sales read per store, by hand or on each store's schedule; its prices sent to
each store's own route (pages/store_table.py). "The run succeeds" is in
running_work_steps.py.

Every quoted value is a Quoted: text with no quote in it, so a step's line
never matches a longer step that starts the same way."""

import parse
from behave import given, register_type, then, when

from pages.store_table import PRICES_FLOW


@parse.with_pattern(r'[^"]+')
def _quoted(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Quoted=_quoted)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _table(context):
    """The scenario's store-table page object."""
    return context.store_table


# -- Given -----------------------------------------------------------------


@given('a package whose table lists the stores "{first:Quoted}", "{second:Quoted}" and "{third:Quoted}"')
def step_table_lists(context, first, second, third):
    _table(context).table(first, second, third)


@given('a package whose table lists the store "{store:Quoted}" with no source')
def step_table_without_source(context, store):
    _table(context).table(store, without_source=[store])


@given('the dataset "{dataset:Quoted}" is read from the table')
def step_read_from_table(context, dataset):
    assert dataset == "sales", "the test package reads the dataset sales from its table"
    _table(context).reads_sales()


@given('the flow "{flow:Quoted}" sends its dataset to the table under the route name "{route:Quoted}"')
def step_sends_to_table(context, flow, route):
    assert flow == PRICES_FLOW, "the test package's flow %s sends the prices" % PRICES_FLOW
    _table(context).sends_prices(route)


@given('the stores "{first:Quoted}", "{second:Quoted}" and "{third:Quoted}" are scheduled at {one:d}, {two:d} and '
       "{three:d} past each hour")  # fmt: skip
def step_scheduled(context, first, second, third, one, two, three):
    _table(context).table(first, second, third)
    _table(context).reads_sales()
    _table(context).scheduled_at([one, two, three])


@given('the stores "{first:Quoted}" and "{third:Quoted}" read from source system {system:w} and "{second:Quoted}" '
       "from source system {other:w}")  # fmt: skip
def step_two_systems(context, first, third, system, second, other):
    _table(context).table(first, second, third)
    _table(context).on_systems({first: system, second: other, third: system})
    _table(context).reads_sales()


@given('the stores "{first:Quoted}" and "{second:Quoted}", which the package\'s code labels "{first_label:Quoted}" '
       'and "{second_label:Quoted}"')  # fmt: skip
def step_labelled(context, first, second, first_label, second_label):
    _table(context).table(first, second)
    _table(context).reads_sales()
    _table(context).labelled({first: first_label, second: second_label})


@given("each store's source holds {count:d} sales")
def step_each_holds(context, count):
    _table(context).holds_sales(count)


@given("a worker for the package is running")
def step_worker_for_the_package(context):
    _ok(_table(context).worker_running())


@given('the flow "{flow:Quoted}" sends the prices to every store\'s own route')
def step_prices_to_each_store(context, flow):
    assert flow == PRICES_FLOW, "the test package's flow %s sends the prices" % PRICES_FLOW
    _table(context).sends_prices()


@given('the system of "{store:Quoted}" is down')
def step_system_down(context, store):
    _table(context).down(store)


# -- When ------------------------------------------------------------------


@when("the developer records the package")
def step_records_the_package(context):
    _table(context).record()


@when('the operator starts a run of the flow "{flow:Quoted}"')
def step_start_run(context, flow):
    _table(context).start_run(flow)


@when("the hour passes {one:d}, {two:d} and {three:d} past")
def step_hour_passes(context, one, two, three):
    minutes = sorted(int(schedule.split()[0]) for schedule in _table(context).schedules.values())
    assert minutes == [one, two, three], "the stores are scheduled at %r past the hour" % minutes
    _table(context).hour_passes()


@when('the system of "{store:Quoted}" is back')
def step_system_back(context, store):
    _table(context).back(store)


# -- Then ------------------------------------------------------------------


@then('the dataset "{dataset:Quoted}" lists the slices "{first:Quoted}", "{second:Quoted}" and "{third:Quoted}"')
def step_lists_slices(context, dataset, first, second, third):
    _ok(_table(context).lists_slices(dataset, [first, second, third]))


@then('the dataset "{dataset:Quoted}" shows its slices as "{first:Quoted}" and "{second:Quoted}"')
def step_shows_slices_as(context, dataset, first, second):
    _ok(_table(context).shows_slices_as(dataset, [first, second]))


@then('the flow "{flow:Quoted}" has the routes "{first:Quoted}", "{second:Quoted}" and "{third:Quoted}"')
def step_has_routes(context, flow, first, second, third):
    _ok(_table(context).has_routes(flow, [first, second, third]))


@then('it is refused, saying the store "{store:Quoted}" has no source to read through')
def step_refused_no_source(context, store):
    _ok(_table(context).refused_no_source(store))


@then('{count:d} runs of the flow "{flow:Quoted}" succeed, one per store, each at its store\'s time')
def step_runs_at_store_times(context, count, flow):
    assert count == len(_table(context).schedules), "the words schedule %d stores" % len(_table(context).schedules)
    _ok(_table(context).runs_at_store_times())


@then('the dataset "{dataset:Quoted}" has version {number:d} of each store\'s slice, with {added:d} records added')
def step_slice_versions(context, dataset, number, added):
    _ok(_table(context).slice_versions(dataset, number, added))


@then('each store\'s slice of the dataset "{dataset:Quoted}" holds the {count:d} sales of its own source')
def step_own_sales(context, dataset, count):
    assert count == _table(context).sales_held, "each store's source holds %d sales" % _table(context).sales_held
    _ok(_table(context).holds_own_sales(dataset))


@then('the deliveries of the price version to "{first:Quoted}" and "{second:Quoted}" are applied')
def step_deliveries_applied(context, first, second):
    _ok(_table(context).applied(first, second))


@then('the delivery to "{route:Quoted}" is failed, to be tried again')
def step_failed_to_try_again(context, route):
    _ok(_table(context).failed_to_try_again(route))


@then('the delivery to "{route:Quoted}" is applied')
def step_delivery_applied(context, route):
    _ok(_table(context).applied(route))

