"""A delivery's deliver task, added where the delivery becomes one a sender may start (engine-tasks, decision 5).

`add_delivery` making a delivery waiting, and `ledger.move` to waiting or reversing, each add one
in their transaction: the engine's own work (#42 round 1 fix 2, no work without a task). The task
names the delivery, its route's flow and the route's package version, whose code delivers it.
The engine's unique rule (one open task per delivery) makes a second add a no-op, so a delivery
back to waiting while its task is still queued keeps that task.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.engine.tasks import NewTask, add_task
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
    add_task(tx, NewTask("deliver", found.flow_id, found.package_version, delivery_id=delivery_id))
