"""Steps of the dashboard's Data pages (stored-data, catalog-and-settings): datasets, slices, versions, two
compared, one record followed, and a dataset's settings (pages/data_pages.py), on the scenario's own dashboard.

The orders and their reads are in stored_data_steps.py and deliveries_steps.py, who is signed in in
connection_pages_steps.py. "The orders" are the scenario's own dataset, "that slice" the one read last."""

import parse
from behave import given, register_type, then, when


@parse.with_pattern(r'[^"]+')
def _text(text):
    """A quoted value without a quote."""
    return text


@parse.with_pattern(r"\d+\.\d{2}")
def _amount(text):
    """An amount, kept as written."""
    return text


register_type(DataText=_text, DataAmount=_amount)

CUSTOMER = "customer"  # the personal field of the orders


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _orders(context):
    """The scenario's dataset, by full name."""
    return context.data_commands.dataset_name()


# -- the dataset and its reads -----------------------------------------------------------------------


@given("a dataset of orders, split by shop and by day, whose customer is personal")
def step_dataset_with_personal(context):
    context.data_commands.give_dataset(personal=[CUSTOMER])


@given('the user has read order {order_id:d} for the customer "{first:DataText}", then again for "{second:DataText}"')
def step_has_read_for_customers(context, order_id, first, second):
    context.customers = (first, second)
    for customer in context.customers:
        context.data_commands.read_order_for(order_id, customer)


# -- the datasets and the slices -----------------------------------------------------------------------


@when("the viewer opens the Data page")
def step_open_data(context):
    context.data_pages.open()


@then("it lists the orders with {slices:d} slice")
def step_lists_orders(context, slices):
    _ok(context.data_pages.lists_dataset_problem(_orders(context), slices))


@when("the viewer opens the orders from there")
def step_open_orders_from_list(context):
    context.data_pages.open_dataset_from_list(_orders(context))


@then('the page of the orders lists the slice "{name:DataText}", at version {version:d}, with {records:d} records')
def step_lists_slice(context, name, version, records):
    _ok(context.data_pages.lists_slice_problem(name, version, records))


# -- a slice's versions --------------------------------------------------------------------------------


@when('the viewer opens the versions of the slice "{name:DataText}"')
def step_open_versions(context, name):
    context.data_pages.open_slice(_orders(context), name)


@then("the page lists version {newer:d} with {changed:d} changed, then version {older:d} with {added:d} added")
def step_lists_versions(context, newer, changed, older, added):
    _ok(context.data_pages.versions_problem([(newer, 0, changed, 0), (older, added, 0, 0)]))


@when('the viewer compares version {first:d} with version {second:d} of the slice "{name:DataText}"')
def step_compare(context, first, second, name):
    context.data_pages.compare(_orders(context), name, first, second)


@when("the viewer compares version {first:d} with version {second:d} of that slice")
def step_compare_that_slice(context, first, second):
    context.data_pages.compare(_orders(context), context.data_commands.current_slice(), first, second)


@then("the page shows the amount of order {order_id:d} changed from {before:DataAmount} to {after:DataAmount}, "
      "and no other order")  # fmt: skip
def step_amount_changed(context, order_id, before, after):
    _ok(context.data_pages.changed_problem(order_id, "amount", before, after))


@then("the page shows the customer of order {order_id:d} changed, both values hidden")
def step_customer_changed_hidden(context, order_id):
    _ok(context.data_pages.changed_hidden_problem(order_id, CUSTOMER))
    _ok(context.data_pages.none_of_problem(context.customers))


# -- one record ----------------------------------------------------------------------------------------


@when("the viewer follows order {order_id:d} on the Data pages")
@when("the operator follows order {order_id:d} on the Data pages")
def step_follow(context, order_id):
    context.data_pages.follow(_orders(context), order_id)


@then("the page shows order {order_id:d} with its customer hidden")
def step_record_customer_hidden(context, order_id):
    _ok(context.data_pages.record_shows_problem(order_id, CUSTOMER, "****"))
    _ok(context.data_pages.none_of_problem(context.customers))


@then("the page shows order {order_id:d} changed by version {newer:d} and added by version {older:d}")
def step_record_history(context, order_id, newer, older):
    _ok(context.data_pages.record_shows_problem(order_id, "order_id", str(order_id)))
    _ok(context.data_pages.history_problem([(newer, "changed"), (older, "added")]))


@then("it shows it applied at the warehouse")
def step_applied_at_warehouse(context):
    _ok(context.data_pages.applied_problem(context.delivery_project.full_name("warehouse")))


@then('it shows order {order_id:d} failed at the warehouse, saying "{reason}"')
def step_failed_at_warehouse_saying(context, order_id, reason):
    _ok(context.data_pages.record_shows_problem(order_id, "order_id", str(order_id)))
    _ok(context.data_pages.failed_problem(context.delivery_project.full_name("warehouse"), reason))


@then("it shows order {order_id:d} failed at the warehouse, without saying why")
def step_failed_at_warehouse(context, order_id):
    _ok(context.data_pages.record_shows_problem(order_id, "order_id", str(order_id)))
    _ok(context.data_pages.failed_problem(context.delivery_project.full_name("warehouse")))


@then("the viewer is told the orders have no record {order_id:d}")
def step_no_record(context, order_id):
    _ok(context.data_pages.no_record_problem(_orders(context), order_id))


# -- the dataset's settings ------------------------------------------------------------------------------


@when("the viewer opens the settings of the orders")
def step_open_settings(context):
    context.data_pages.open_settings(_orders(context))


@then("the page of the orders lists their settings, with none to change")
def step_lists_settings(context):
    _ok(context.data_pages.only_shown_problem())


@then("a change of the tries of the orders the viewer sends is refused")
def step_change_refused(context):
    _ok(context.data_pages.change_refused_problem(_orders(context)))
