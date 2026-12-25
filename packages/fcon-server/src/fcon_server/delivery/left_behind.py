"""The deliveries a package's new version leaves behind (package-switch; issue 179, convention 19).

When a switch takes effect, a flow the new version no longer has stops. Its deliver tasks not
started must not leave their deliveries waiting for a task that never comes:

- the route is still in the code, under another flow, reading the same dataset: the task moves to that flow and the new
  version. The delivery stays as it is, so it goes on in its order, from its first block not done.
- the route left the code too, or reads another dataset now: no code can send the delivery, so it
  ends skipped, saying why, and its task is cancelled. A route that comes back to the code, or to
  the dataset, starts from the current state (ADR 0034), and a skipped delivery does not stand in
  its way. That state holds every record there is, but names none deleted meanwhile, as at any
  start of a route: those stay at the destination, as the reason says.
- the route now replaces whole slices, and the delivery holds only changes: sent so, it would remove
  the records that did not change. It is skipped, and a catch-up sends the slice's current state.

A worker ends a delivery the second way too, when its task was already started, or its flow stayed,
as the route left (`end_without_route`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery import ledger
from fcon_server.delivery.deliver_tasks import RouteFlow, route_flow
from fcon_server.delivery.ledger import Content
from fcon_server.delivery.operating import catch_up_after
from fcon_server.delivery.order import is_being_delivered, lock_slices
from fcon_server.delivery.routes import route, route_is_in_code
from fcon_server.engine.operators import cancel_task
from fcon_server.engine.waits import wake_budget_waiters
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Transaction

ROUTE_LEFT = (
    "its route is no longer in the code; switch to a version that has the route, "
    "and it starts again from the dataset's current state (records deleted meanwhile stay at the destination)"
)
OTHER_DATASET = "its route now reads another dataset, and starts from that one's current state"
REPLACES_SLICES = "its route now replaces whole slices, so the slice's current state is sent instead"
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
    content: Content
    waits_for_budget: str | None
    is_route_in_code: bool


# Locked, so none is claimed meanwhile. One another transaction holds is waited for and looked at again:
# claimed by then, it is started work, left to its worker; queued again by its budget's wake, it is settled here.
_UNSTARTED = """
    SELECT task.id, task.row_version, delivery.id AS delivery_id, delivery.route_id, delivery.partition_id,
        delivery.dataset_id, delivery.content, task.waits_for_budget, route.is_in_code AS is_route_in_code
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
    A delivery another sender is sending now keeps its task, whose worker then settles it. No slice
    is locked, only each delivery's row, which its senders lock too: a seal holding a slice waits
    for the catalog this transaction holds, and a large backlog would need a lock per slice.
    """
    stranded: list[tuple[_Task, str]] = []
    moved = 0
    for task in tx.fetch_all(_Task, _UNSTARTED, {"flows": list(flow_ids)}):
        flow = route_flow(tx, task.route_id) if task.is_route_in_code else None
        why = ROUTE_LEFT if flow is None else _misfit(tx, task)
        if flow is None or why is not None:
            stranded.append((task, why or ROUTE_LEFT))
            continue
        _move(tx, task, flow)
        moved += 1
    ended = [(task, why) for task, why in stranded if _end(tx, task.delivery_id, why)]
    for task, why in ended:
        cancel_task(tx, task.id, task.row_version)
        delivery = ledger.read(tx, task.delivery_id)
        if delivery.state == "skipped" and delivery.reason == REPLACES_SLICES:  # not one an operator skipped, or held
            catch_up_after(tx, delivery)
    return Settled(moved, len(ended))


def _misfit(tx: Transaction, task: _Task) -> str | None:
    """Why the task's delivery can't be sent by its route as the code declares it now; None when it can."""
    now = route(tx, task.route_id)
    if now.dataset_id != task.dataset_id:
        return OTHER_DATASET
    return REPLACES_SLICES if now.replaces_slices and task.content != "state" else None


def _move(tx: Transaction, task: _Task, flow: RouteFlow) -> None:
    """Moves the task to the flow and its version, its "not before" kept; one waiting for a budget is queued to ask again.

    Its waits so far were the old version's budget's, so they are not counted against the new one's,
    and it asks at once rather than when the old budget's window ends.
    """
    row_version = task.row_version
    if task.waits_for_budget is not None:
        row_version += wake_budget_waiters(tx, task.waits_for_budget, only=task.id)
    values = {"flow_id": flow.flow_id, "package_version": flow.package_version}
    asks_afresh = {"budget_waits_without_progress": 0, "budget_waited_until": None}
    tx.update(TASK, {"id": task.id}, values | asks_afresh, row_version)


def end_without_route(tx: Transaction, delivery_id: UUID) -> bool:
    """Ends, for a worker, a delivery whose route left the code, as `_end` does; False when it is to be tried again later.

    So it is while another sender is sending it, and when the route is back in the code: a switch
    back locks the slice, as this does, and starts the route with its open starting delivery.
    """
    found = ledger.read(tx, delivery_id)
    lock_slices(tx, [(found.route_id, found.partition_id)])
    if route_is_in_code(tx, found.route_id):
        return False
    return _end(tx, delivery_id, ROUTE_LEFT)


def _end(tx: Transaction, delivery_id: UUID, why: str) -> bool:
    """Ends a delivery nothing can send as it is, saying `why`; False, changing nothing, while another sender is sending it.

    One to be sent, cut short or failed is skipped; a reverse not finished is given up, the
    delivery applied as it was. One held for a person, or ended, stays as it is.
    """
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
