"""Steps of the webhooks capability: the shop's system, or a stranger, posting
the orders' events to the hub's webhook, signed with the secret the operator
set on the connection "shop-orders", or with another, or unsigned
(pages/shop_webhook.py), and the orders delivered to the test warehouse by a
worker (pages/events_project.py, pages/scenario_engine.py).

What the warehouse holds and what the inbox shows are the events-and-readiness
steps' (events_and_readiness_steps.py), as is the dataset of orders pushed from
the command line.

Every quoted value is a WName: text with no quote in it."""

import parse
from behave import given, register_type, then, when

from pages import delivery_project as dp
from pages import event_commands as ec
from pages import events_project as ep
from pages import shop_webhook as sw

TWO_MIB = 2 * sw.MIB


@parse.with_pattern(r'[^"]+')
def _name(text):
    """A quoted value: any text without a quote."""
    return text


register_type(WName=_name)


def _ok(problem):
    """Fails the step with the page object's reason, when it gave one."""
    assert problem is None, problem


def _webhook(context):
    return context.shop_webhook


# -- the dataset and its secret -----------------------------------------------------------


@given('a dataset of orders sent by the shop\'s webhook, delivered to the route "{route:WName}"')
def step_orders_by_webhook(context, route):
    assert route == dp.WAREHOUSE, "the project's orders go to %r, not %r" % (dp.WAREHOUSE, route)
    project = context.events_project
    project.declare(orders_kind=ep.WEBHOOK)
    project.record_declared()
    context.scenario_engine.switch_on(dp.ORDERS_FLOW)


@given("the operator has set the webhook's secret")
def step_secret_set(context):
    _webhook(context).operator_sets_secret()


# -- what is sent ---------------------------------------------------------------------------


@when('the shop\'s webhook sends the event "{event_id:WName}" with order {order_id:d}, status "{status:WName}", '
      "signed with the secret")  # fmt: skip
def step_webhook_sends(context, event_id, order_id, status):
    _webhook(context).send([ec.full_event(order_id, status, event_id)])


@when('the shop\'s webhook sends the event "{event_id:WName}" with order {order_id:d}, status "{status:WName}", '
      "signed with the secret, twice")  # fmt: skip
def step_webhook_sends_twice(context, event_id, order_id, status):
    _webhook(context).send([ec.full_event(order_id, status, event_id)])
    _webhook(context).send([ec.full_event(order_id, status, event_id)])


@when('someone sends the event "{event_id:WName}" with order {order_id:d}, status "{status:WName}", signed with '
      "another secret")  # fmt: skip
def step_sends_other_secret(context, event_id, order_id, status):
    _webhook(context).send([ec.full_event(order_id, status, event_id)], signed_with=sw.OTHER_SECRET)


@when('someone sends the event "{event_id:WName}" with order {order_id:d}, status "{status:WName}", unsigned')
def step_sends_unsigned(context, event_id, order_id, status):
    _webhook(context).send([ec.full_event(order_id, status, event_id)], signed_with=None)


@when("the shop's webhook sends 2 MiB of events, signed with the secret")
def step_webhook_sends_large(context):
    _webhook(context).send_large(TWO_MIB)


@when('the shop\'s webhook sends order {order_id:d} with the id "{event_id:WName}" and order {other:d} with no id, '
      "signed with the secret")  # fmt: skip
def step_webhook_sends_one_without_id(context, order_id, event_id, other):
    without_id = {"record": {"order_id": other, "status": "paid"}}
    _webhook(context).send([ec.full_event(order_id, "paid", event_id), without_id])


# -- what the hub answers -------------------------------------------------------------------


@then("the hub answers that it took {count:d} event")
def step_answers_taken(context, count):
    _ok(_webhook(context).said_taken(count))


@then("the hub answers the second time that it took no event and counted {count:d} repeat")
def step_answers_repeat(context, count):
    _ok(_webhook(context).said_taken(0, repeated=count, which=1))


@then("the hub refuses it as not signed by the shop")
def step_refused_not_signed(context):
    _ok(_webhook(context).refused_not_signed())


@then("the hub refuses it as too large")
def step_refused_too_large(context):
    _ok(_webhook(context).refused_too_large())


@then("the hub refuses it, saying event {place:d} has no id")
def step_refused_event_without_id(context, place):
    _ok(_webhook(context).refused_event_without_id(place))


@then("the server's log says the webhook's secret is not set")
def step_logged_secret_not_set(context):
    _ok(_webhook(context).logged_secret_not_set())
