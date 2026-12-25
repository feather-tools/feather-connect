"""The deliveries a package's new version leaves behind (package-switch; issue 179, convention 19).

When a switch takes effect, a flow the new version no longer has stops. Its deliver tasks not
started must not leave their deliveries waiting for a task that never comes:

- the route is still in the code, under another flow, reading the same dataset: the task moves to that flow and the new
  version. The delivery stays as it is, so it goes on in its order, from its first block not done.
- the route left the code too, or reads another dataset now: no code can send the delivery, so it
  ends skipped, saying why, and its task is cancelled. Nothing is lost: a route that comes back to
  the code, or to the dataset, starts from the current state (ADR 0034), and a skipped delivery
  does not stand in its way.

A worker ends a delivery the second way too, when its task was already started, or its flow stayed,
as the route left (`end_without_route`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery import ledger
from fcon_server.delivery.deliver_tasks import RouteFlow, route_flow
from fcon_server.delivery.order import is_being_delivered, lock_slices
from fcon_server.delivery.routes import route
from fcon_server.engine.operators import cancel_task
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Transaction

ROUTE_LEFT = (
    "its route is no longer in the code; switch to a version that has the route, "
    "and it starts again from the dataset's current state"
)
OTHER_DATASET = "its route now reads another dataset, and starts from that one's current state"
REVERSE_LEFT = "its undo did not finish: its route is no longer in the code as it was, so undo it at the destination"


@dataclass(frozen=True)
class Settled:
    """How many deliveries of dropped flows go on with the new version, and how many ended with their route."""

    moved: int
    ended: int


@dataclass(frozen=True)
class _Task:
    """A dropped flow's deliver task not started, with its delivery's route and slice."""

    id: UUID
    row_version: int
    delivery_id: UUID
    route_id: UUID
    partition_id: UUID
    dataset_id: UUID
    is_route_in_code: bool


# Locked, so none is claimed meanwhile. One another transaction holds is waited for and looked at again:
# claimed by then, it is started work, left to its worker; queued again by its budget's wake, it is settled here.
_UNSTARTED = """
    SELECT task.id, task.row_version, delivery.id AS delivery_id, delivery.route_id, delivery.partition_id,
        delivery.dataset_id, route.is_in_code AS is_route_in_code
    FROM fcon.task AS task
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = task.tenant_id AND delivery.id = task.delivery_id
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE task.tenant_id = %(tenant_id)s AND delivery.tenant_id = %(tenant_id)s AND route.tenant_id = %(tenant_id)s
        AND task.flow_id = ANY(%(flows)s::uuid[]) AND task.kind = 'deliver' AND task.state IN ('queued', 'waiting')
    ORDER BY task.id FOR UPDATE OF task
"""


def settle_dropped_flows(tx: Transaction, flow_ids: Sequence[UUID]) -> Settled:
    """Moves each unstarted deliver task of the flows, which left the code, to its route's flow now, or ends it and its delivery.

    Called in the transaction that takes a switch live, once the catalog's entries have moved.
    A delivery another sender is sending now keeps its task, whose worker then settles it.
    """
    stranded: list[tuple[_Task, str]] = []
    moved = 0
    for task in tx.fetch_all(_Task, _UNSTARTED, {"flows": list(flow_ids)}):
        flow = route_flow(tx, task.route_id) if task.is_route_in_code else None
        if flow is None:
            stranded.append((task, ROUTE_LEFT))
            continue
        if route(tx, task.route_id).dataset_id != task.dataset_id:
            stranded.append((task, OTHER_DATASET))
            continue
        _move(tx, task, flow)
        moved += 1
    lock_slices(tx, [(task.route_id, task.partition_id) for task, _ in stranded])  # all first, sorted, as a seal does
    ended = [task for task, why in stranded if end_without_route(tx, task.delivery_id, why)]
    for task in ended:
        cancel_task(tx, task.id, task.row_version)
    return Settled(moved, len(ended))


def _move(tx: Transaction, task: _Task, flow: RouteFlow) -> None:
    """Moves the task to the flow and its version, its "not before" kept; one waiting for a budget is queued to ask again."""
    values = {"flow_id": flow.flow_id, "package_version": flow.package_version, "state": "queued"}
    tx.update(TASK, {"id": task.id}, values | {"waiting_reason": None, "waits_for_budget": None}, task.row_version)


def end_without_route(tx: Transaction, delivery_id: UUID, why: str = ROUTE_LEFT) -> bool:
    """Ends a delivery nothing can send, its route having left the code or its dataset, saying `why`; False, changing nothing, while another sender is sending it.

    One to be sent, cut short or failed is skipped; a reverse not finished is given up, the
    delivery applied as it was. One held for a person, or ended, stays as it is.
    """
    found = ledger.read(tx, delivery_id)
    lock_slices(tx, [(found.route_id, found.partition_id)])
    delivery = ledger.read(tx, delivery_id, held=True)
    if is_being_delivered(tx, delivery):
        return False
    if delivery.state == "reversing":
        ledger.move(tx, delivery, "applied", {"reason": REVERSE_LEFT})
        return True
    if delivery.state == "applying":  # the table of moves joins it to skipped through failed
        ledger.move(tx, delivery, "failed")
        delivery = ledger.read(tx, delivery_id, held=True)
    if delivery.state in {"waiting", "failed"}:
        ledger.move(tx, delivery, "skipped", {"reason": why})
    return True
