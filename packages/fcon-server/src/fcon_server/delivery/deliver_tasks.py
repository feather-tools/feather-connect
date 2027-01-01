"""A delivery's deliver task, added where the delivery becomes one a sender may start (engine-tasks, decision 5).

`add_delivery` making a delivery waiting, and `ledger.move` to waiting or reversing, each add one
in their transaction: the engine's own work (#42 round 1 fix 2, no work without a task). The task
names the delivery, its route's flow and the route's package version, whose code delivers it.
The engine's unique rule (one open task per delivery) makes a second add a no-op, so a delivery
back to waiting while its task is still queued keeps that task.
It has the trigger of the read that made its version (a forced delivery's is manual: an operator
asked for it), so an event's change goes to the
destinations as urgently as it was read; and since a route's deliveries of a slice go in order, it
lends that trigger to the ones waiting in front of it, and to one tried again in front of it later
(ADR 0056).
A deliver task that finds an earlier delivery of its route and slice still to go waits for that
predecessor, taking no worker's place; `wake_next` queues it again in the transaction that ends the one
in front (#202 group 3, #254). The sweeper's `wake_missed_deliveries` is the safety net.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_sdk.core.order import DONE_FOR_ORDERING
from fcon_server.engine import ENGINE
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import URGENT, Trigger
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class RouteFlow:
    """A route's flow entry and its package version, as the deliver task names them."""

    flow_id: UUID
    package_version: str


# The route's current definition names its flow by its full name ("flow", fcon_sdk.catalog).
_ROUTE_FLOW = """
    SELECT flow.id AS flow_id, version.version AS package_version
    FROM fcon.catalog_entry AS route
    JOIN fcon.package_version AS version ON version.tenant_id = route.tenant_id AND version.id = route.package_version_id
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = route.tenant_id AND definition.package_version_id = route.package_version_id
            AND definition.entry_id = route.id
    JOIN fcon.catalog_entry AS flow
        ON flow.tenant_id = route.tenant_id AND flow.kind = 'flow' AND flow.name = definition.definition ->> 'flow'
    WHERE route.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND definition.tenant_id = %(tenant_id)s AND flow.tenant_id = %(tenant_id)s AND route.id = %(route_id)s
"""


@dataclass(frozen=True)
class _Started:
    """What started the read behind a delivery."""

    trigger: Trigger


# The task that read the delivery's version (a version keeps its read task's id): for a slice a record
# moved out of, the version of the same commit. A delivery made from no one read (a route's first state,
# or one of a read made by a command) has none. A forced delivery is an operator's force push: manual work.
_STARTED_BY = """
    SELECT 'manual' AS trigger FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND id = %(delivery_id)s AND kind = 'forced'
    UNION ALL
    SELECT task.trigger
    FROM fcon.delivery AS delivery
    JOIN fcon.version AS version
        ON version.tenant_id = delivery.tenant_id AND version.dataset_id = delivery.dataset_id
            AND version.commit_number = delivery.commit_number
            AND (version.id = delivery.version_id OR (delivery.version_id IS NULL AND delivery.kind = 'moved_out'))
    JOIN fcon.task AS task ON task.tenant_id = version.tenant_id AND task.id = version.read_id
    WHERE delivery.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND task.tenant_id = %(tenant_id)s AND delivery.id = %(delivery_id)s
    LIMIT 1
"""

# The urgent trigger of an open deliver task of the same route and slice, its delivery after this one:
# a delivery tried again in front of it takes it, as one waiting in front of it was lent it.
_BORROWED = """
    SELECT behind_task.trigger
    FROM fcon.delivery AS this
    JOIN fcon.delivery AS behind
        ON behind.tenant_id = this.tenant_id AND behind.route_id = this.route_id
            AND behind.partition_id = this.partition_id
            AND (behind.commit_number, behind.id) > (this.commit_number, this.id)
    JOIN fcon.task AS behind_task ON behind_task.tenant_id = behind.tenant_id AND behind_task.delivery_id = behind.id
    WHERE this.tenant_id = %(tenant_id)s AND behind.tenant_id = %(tenant_id)s
        AND behind_task.tenant_id = %(tenant_id)s AND this.id = %(delivery_id)s
        AND behind_task.state IN ('queued', 'waiting', 'claimed') AND behind_task.trigger = ANY(%(urgent)s::text[])
    ORDER BY behind_task.trigger = 'manual' DESC
    LIMIT 1
"""

_SET_TRIGGER = """
    UPDATE fcon.task SET trigger = %(trigger)s, updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""

# The scheduled deliver tasks not yet claimed of the same route and slice, their delivery before this
# one. One held by a claim right now is left out, not waited for: it is about to run. One parked on its
# budget's scheduled share is queued, so its next claim tries the urgent share.
_LEND = """
    UPDATE fcon.task AS task
    SET trigger = %(trigger)s,
        state = CASE WHEN task.waiting_reason = 'budget' THEN 'queued' ELSE task.state END,
        not_before = CASE WHEN task.waiting_reason = 'budget' THEN statement_timestamp() ELSE task.not_before END,
        waits_for_budget = CASE WHEN task.waiting_reason = 'budget' THEN NULL ELSE task.waits_for_budget END,
        waiting_reason = CASE WHEN task.waiting_reason = 'budget' THEN NULL ELSE task.waiting_reason END,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = task.row_version + 1
    FROM (
        SELECT ahead_task.id
        FROM fcon.delivery AS urgent
        JOIN fcon.delivery AS ahead
            ON ahead.tenant_id = urgent.tenant_id AND ahead.route_id = urgent.route_id
                AND ahead.partition_id = urgent.partition_id
                AND (ahead.commit_number, ahead.id) < (urgent.commit_number, urgent.id)
        JOIN fcon.task AS ahead_task ON ahead_task.tenant_id = ahead.tenant_id AND ahead_task.delivery_id = ahead.id
        WHERE urgent.tenant_id = %(tenant_id)s AND ahead.tenant_id = %(tenant_id)s
            AND ahead_task.tenant_id = %(tenant_id)s AND urgent.id = %(delivery_id)s
            AND ahead_task.state IN ('queued', 'waiting') AND ahead_task.trigger <> ALL(%(urgent)s::text[])
        FOR UPDATE OF ahead_task SKIP LOCKED
    ) AS lent
    WHERE task.tenant_id = %(tenant_id)s AND task.id = lent.id
"""


class RouteWithoutFlowError(Exception):
    """A route's definition names a flow its catalog does not have: its deliveries can't get a task."""


@dataclass(frozen=True)
class _Name:
    """A catalog entry's full name."""

    name: str


_ROUTE_NAME = "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(route_id)s"


def route_flow(tx: Transaction, route_id: UUID) -> RouteFlow | None:
    """The flow and package version the route's deliver tasks run on now; None when its definition names no flow in the catalog."""
    return tx.fetch_one(RouteFlow, _ROUTE_FLOW, {"route_id": route_id})


def add_deliver_task(tx: Transaction, route_id: UUID, delivery_id: UUID) -> None:
    """Adds the delivery's deliver task, of its route's flow and package version, unless it has one open.

    Raises `RouteWithoutFlowError` when the route's definition names no flow in its catalog,
    which a recorded package never does.
    """
    found = route_flow(tx, route_id)
    if found is None:
        route = tx.fetch_one(_Name, _ROUTE_NAME, {"route_id": route_id})
        raise RouteWithoutFlowError(f"the route {route.name if route else route_id} names no flow in the catalog")
    trigger = _started_by(tx, delivery_id)
    add_task(tx, NewTask("deliver", found.flow_id, found.package_version, delivery_id=delivery_id, trigger=trigger))
    if trigger in URGENT:
        params = {"trigger": trigger, "delivery_id": delivery_id, "urgent": list(URGENT)}
        tx.execute(_LEND, params | {"now": tx.now(), "engine": ENGINE})


# The open task of the route and slice's first delivery not done, when it waits for its predecessor. The
# subquery reads the slice's deliveries as the caller's transaction left them, so a delivery that just
# failed, still first, wakes nothing: the ones behind it wait for it.
_WAKE_NEXT = """
    UPDATE fcon.task SET state = 'queued', waiting_reason = NULL, not_before = statement_timestamp(),
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND kind = 'deliver' AND state = 'waiting' AND waiting_reason = 'predecessor'
        AND delivery_id = (
            SELECT id FROM fcon.delivery
            WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = %(partition_id)s
                AND state <> ALL(%(done)s)
            ORDER BY commit_number, id LIMIT 1
        )
"""


def wake_next(tx: Transaction, route_id: UUID, partition_id: UUID) -> None:
    """Queues again the task of the route and slice's first delivery not done, when it waits for its predecessor."""
    params = {"route_id": route_id, "partition_id": partition_id, "done": sorted(DONE_FOR_ORDERING)}
    tx.execute(_WAKE_NEXT, params | {"now": tx.now(), "engine": ENGINE})


def borrow_urgency(tx: Transaction, task_id: UUID, delivery_id: UUID) -> bool:
    """Gives the delivery's task the urgency of an open delivery behind it, when one has it; whether it did.

    For a claimed task, which none lent it to: it parks on its budget, and its next claim may try
    the urgent share (ADR 0056; #214).
    """
    borrowed = tx.fetch_one(_Started, _BORROWED, {"delivery_id": delivery_id, "urgent": list(URGENT)})
    if borrowed is None:
        return False
    tx.execute(_SET_TRIGGER, {"id": task_id, "trigger": borrowed.trigger, "now": tx.now(), "engine": ENGINE})
    return True


def _started_by(tx: Transaction, delivery_id: UUID) -> Trigger:
    """What started the delivery's read, a poll when no one read did; or the urgency of a delivery behind it."""
    found = tx.fetch_one(_Started, _STARTED_BY, {"delivery_id": delivery_id})
    trigger: Trigger = "poll" if found is None else found.trigger
    if trigger in URGENT:
        return trigger
    borrowed = tx.fetch_one(_Started, _BORROWED, {"delivery_id": delivery_id, "urgent": list(URGENT)})
    return trigger if borrowed is None else borrowed.trigger
