"""Steps of the route-transforms capability on the real engine: a transform that looks up the
dataset "customers" sees one state of it per delivery and per read (design decision 4). The
orders go to the route "crm" with `fcon data deliver`, and are tried again and replayed with
the ledger's commands (pages/delivery_project.py, pages/delivery_commands.py); a read that runs
the orders' dataset transform is a run of their flow on a worker (pages/workers.py). The
in-memory scenarios of the same capability are in flow_testing_steps.py.

Every quoted value is a Name: text with no quote in it."""

import parse
from behave import given, register_type, then, when

from pages import delivery_commands as dc
from pages import delivery_project as dp


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


register_type(Name=_name)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _orders_in_one_slice(context, environment):
    """The environment started, and the scenario's reads and ledger meaning the project's orders' one slice."""
    context.server_commands.start(environment)
    context.data_commands.use_dataset(context.delivery_project.orders_dataset)
    context.data_commands.name_slice(dp.UNSPLIT_SLICE)


def _read_customer(context, customer, name, setup=False):
    """`fcon data read` of the customer, with that name, into the dataset "customers"."""
    record = {dp.CUSTOMER_KEY: customer, "name": name}
    return context.data_commands.read_unsplit(context.delivery_project.customers_dataset, dp.CUSTOMER_KEY,
                                              [record], setup=setup)  # fmt: skip


def _read_order(context, order_id, customer):
    """`fcon data read` of the order of that customer into the orders, as setup."""
    record = {"order_id": order_id, dp.CUSTOMER_KEY: customer}
    context.data_commands.read_unsplit(context.delivery_project.orders_dataset, "order_id", [record], setup=True)


# -- the project and the dataset it looks up ------------------------------------


@given('a dataset of orders on "{environment:Name}", delivered to the route "{route:Name}", which adds the '
       "customer's name to each order")  # fmt: skip
def step_orders_to_route_adding_names(context, environment, route):
    assert route == dp.CRM, "the project's route that adds the customer's name is %r" % dp.CRM
    context.delivery_project.give_route_adding_names()
    _orders_in_one_slice(context, environment)


@given('a dataset of orders on "{environment:Name}" whose transform adds the customer\'s name to each order')
def step_orders_read_adding_names(context, environment):
    context.delivery_project.give_read_adding_names()
    _orders_in_one_slice(context, environment)


@given('the dataset "{dataset:Name}" holds customer {customer:d} named "{name:Name}", as its version {version:d}')
def step_customers_hold(context, dataset, customer, name, version):
    assert dataset == dp.CUSTOMERS, "the project's transforms look up %r" % dp.CUSTOMERS
    result = _read_customer(context, customer, name, setup=True)
    sealed = context.data_commands.sealed_numbers(result)
    assert sealed == [version], "the read of %s sealed %r, not version %d; %r" % (dataset, sealed, version, result)


# -- reads and deliveries ----------------------------------------------------------


@given("the user has read order {order_id:d} of customer {customer:d}")
def step_has_read_customer_order(context, order_id, customer):
    _read_order(context, order_id, customer)


@given('the user has read order {order_id:d} of customer {customer:d}, and it has reached "{route:Name}"')
def step_has_read_and_delivered(context, order_id, customer, route):
    _read_order(context, order_id, customer)
    context.deliveries.delivered_as_setup(route)
    postings = context.delivery_project.postings_of(order_id, route)
    assert len(postings) == 1, "%s holds %r of order %d" % (route, postings, order_id)


@given('the first attempt to deliver version {version:d} to "{route:Name}" asks to try again')
def step_first_attempt_asks_again(context, version, route):
    context.delivery_project.asks_to_try_again_once()
    context.deliveries.delivered_as_setup(route)
    assert context.delivery_project.asked_to_try_again(), "%s was not given a block to answer" % route
    delivery, shown = context.deliveries.delivery(version, route=route)
    assert delivery.get("state") != dc.APPLIED, "the delivery was applied at its first attempt; %s" % shown
    context.delivery_meant = (version, route)


@when('customer {customer:d} is renamed "{name:Name}" and the delivery is tried again')
def step_renamed_and_tried_again(context, customer, name):
    _read_customer(context, customer, name, setup=True)
    _version, route = context.delivery_meant
    context.deliveries.deliver(route)


@when('customer {customer:d} is renamed "{name:Name}" and the user replays version {version:d} to "{route:Name}"')
def step_renamed_and_replayed(context, customer, name, version, route):
    _read_customer(context, customer, name, setup=True)
    context.deliveries.ended_well(context.deliveries.replay(version, dc.REPLAY_REASON, route))
    context.deliveries.deliver(route)
    context.delivery_meant = (version, route)


@when("the user reads order {order_id:d} of customer {customer:d}")
def step_reads_on_worker(context, order_id, customer):
    project = context.delivery_project
    project.source_holds([{"order_id": order_id, dp.CUSTOMER_KEY: customer}])
    run_id = context.workers.run_project_flow(project.folder, dp.PACKAGE, dp.ORDERS_FLOW, project.version_text())
    _ok(context.workers.run_succeeded(run_id))


# -- what was sent, kept and pinned ----------------------------------------------------


@then('"{route:Name}" received order {order_id:d} with the customer name "{name:Name}" again')
def step_received_name_again(context, route, order_id, name):
    version, _route = context.delivery_meant
    replays = context.deliveries.replays(version, route)
    assert [each.get("state") for each in replays] == [dc.APPLIED], "the replays of version %d: %r" % (
        version, replays)  # fmt: skip
    _ok(context.delivery_project.received_customer_name(route, order_id, name))


@then('the delivery says it looked up "{dataset:Name}" as of its version {version:d}')
def step_delivery_looked_up(context, dataset, version):
    delivered, route = context.delivery_meant
    pinned, shown = context.deliveries.looked_up(delivered, route, context.delivery_project.full_name(dataset))
    assert pinned == [version], "the delivery looked up %s as of %r; %s" % (dataset, pinned, shown)


@then('version {number:d} of the orders holds order {order_id:d} with the customer name "{name:Name}"')
def step_version_holds_name(context, number, order_id, name):
    version, _listed = context.data_commands.version(number)
    followed, shown = context.data_commands.follow(order_id, as_of=version.commit)
    found = followed.fields.get(dp.CUSTOMER_NAME_FIELD)
    assert found == name, "order %d's customer name is %r at version %d; %r" % (order_id, found, number, shown)
    context.version_meant = number


@then('the version says it looked up "{dataset:Name}" as of its version {version:d}')
def step_version_looked_up(context, dataset, version):
    shown, listed = context.data_commands.version(context.version_meant)
    full_name = context.delivery_project.full_name(dataset)
    pinned = [number for name, number, _commit in shown.lookups if name == full_name]
    assert pinned == [version], "version %d looked up %s as of %r; %r" % (context.version_meant, dataset, pinned,
                                                                          listed)  # fmt: skip
