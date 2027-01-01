"""An operator's moves of one delivery, from its page or the API: retry, skip, supersede, replay and reverse (#209).

Each takes the caller and the delivery as the page or the API read it (its id and row version),
checks who may, and makes the ledger's own move (`delivery.operating`) only while the delivery is
still at that version (convention 13). The caller's context names who acted and carries the
reason, which the audit records keep.

- `retry`: requeues the failed delivery's failed task, as the page's Retry and `fcon retry` do, in
  the transaction that checked the delivery's version; a failed delivery whose task did not fail
  waits again with fresh tries. Any other delivery is refused. A reason where the environment
  needs one (design decision 3).
- `skip`, `supersede`, `replay` and `reverse` always need a reason: a missing one is refused and
  audited. One being tried again is skipped only between its tries (`operating.skip`); a replay
  is a new delivery of the version; a reverse has the next try undo the delivery at its
  destination.
- `reverse_again` and `give_up_reverse` move an undo that used its tries, always with a reason: it
  is tried again with fresh tries, or given up, leaving the delivery applied (#202 group 2 D).
- `cross_reference` shows a record's id at the destination on a route, and
  `correct_cross_reference` corrects it in the row read, at its row version, always with a reason
  (build 3b).
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.api import runs
from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.delivery import ledger, operating, resending
from fcon_server.delivery.acting import NeedsWhyError
from fcon_server.delivery.browsing import route_in_code
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.resending import CrossReference, ReferenceRead
from fcon_server.delivery.routes import RouteNotInCodeError
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import CROSS_REFERENCE, DELIVERY, Table
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require


@dataclass(frozen=True)
class DeliveryRead:
    """A delivery as its page or the API read it: its id, and its row version."""

    id: UUID
    row_version: int


@dataclass(frozen=True)
class CrossReferenceRead:
    """A key's id at the destination as the API read it: the route's full name, the key, its row's id and version."""

    route: str
    key: str
    id: UUID
    row_version: int


@dataclass(frozen=True)
class _Task:
    """A delivery's newest task: its id, state and row version."""

    id: UUID
    state: str
    row_version: int


_LAST_TASK = """
    SELECT id, state, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY created_at DESC, id DESC LIMIT 1
"""


def _held_as_read(tx: Transaction, read: DeliveryRead) -> ledger.Delivery:
    """The delivery locked as every move locks it (its route and slice, then its row), still at the version read.

    Raises `NotFoundError` when the tenant has no such delivery, and `ChangedBySomeoneElseError`
    when it moved since it was read.
    """
    try:
        found = ledger.read(tx, read.id)
    except LookupError:
        raise NotFoundError from None
    lock_slices(tx, [(found.route_id, found.partition_id)])
    held = ledger.read(tx, read.id, held=True)
    if held.row_version != read.row_version:
        raise ChangedBySomeoneElseError
    return held


def _why(store: Store, caller: Caller, row: tuple[Table, str], what: str) -> str:
    """The reason in the caller's context; raises `NeedsWhyError` when it gives none, audited against `row`."""
    why = (caller.context.reason or "").strip()
    if not why:
        refused = NeedsWhyError(what)
        with store.transaction(caller.context) as tx:
            tx.refuse(*row, f"{refused}.")
        raise refused
    return why


def retry(store: Store, caller: Caller, environment: Environment, read: DeliveryRead) -> None:
    """Tries the failed delivery again, for an operator or above: its failed task requeued, else it waits again.

    Raises `NeedsAReasonError` in a protected environment without a reason (audited),
    `NotFoundError`, `ChangedBySomeoneElseError`, the ledger's `StateMoveError` for a delivery
    that is not failed, and what `fcon_server.api.runs.retry` raises for its task.
    """
    require(store, caller, Action.RETRY_TASKS)
    require_a_reason(store, caller, environment, (DELIVERY, str(read.id)))
    with store.transaction(caller.context) as tx:
        delivery = _held_as_read(tx, read)
        if delivery.state != "failed":  # the ledger would also take a held one to waiting, letting its holds go
            raise ledger.StateMoveError(f"only a failed delivery is retried: this one is {delivery.state}")
        task = tx.fetch_one(_Task, _LAST_TASK, {"id": read.id})
        if task is not None and task.state == "failed":
            runs.requeue(tx, task.id, task.row_version)
        else:
            operating.retry(tx, delivery.id)


def skip(store: Store, caller: Caller, read: DeliveryRead) -> UUID | None:
    """Skips the waiting, held or failed delivery, or one between its tries, saying why; for an operator or above.

    Gives the catch-up made, if any. Raises `NeedsWhyError` without a reason (audited),
    `NotFoundError`, `ChangedBySomeoneElseError`, `OperationRefusedError` while a try is sending,
    and the ledger's `StateMoveError` for a delivery in another state.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    why = _why(store, caller, (DELIVERY, str(read.id)), "skipping a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        return operating.skip(tx, read.id, why)


def supersede(store: Store, caller: Caller, read: DeliveryRead, by_id: UUID) -> None:
    """Supersedes the failed delivery by the later one `by_id` of its slice, saying why; for an operator or above.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError` for either delivery missing,
    `ChangedBySomeoneElseError`, and what `operating.supersede` refuses.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    _why(store, caller, (DELIVERY, str(read.id)), "superseding a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        try:
            operating.supersede(tx, read.id, by_id)
        except LookupError:
            raise NotFoundError from None


def replay(store: Store, caller: Caller, read: DeliveryRead) -> UUID:
    """Makes a new delivery of the delivery's version, saying why, for an operator or above; gives its id.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError`, `ChangedBySomeoneElseError`,
    and what `operating.replay` refuses, a route no longer in the code among them.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    why = _why(store, caller, (DELIVERY, str(read.id)), "replaying a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        try:
            return operating.replay(tx, read.id, why)
        except RouteNotInCodeError:
            raise _route_gone("replayed") from None


def reverse(store: Store, caller: Caller, read: DeliveryRead) -> None:
    """Has the applied delivery undone at its destination, saying why, for an operator or above.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError`, `ChangedBySomeoneElseError`,
    and what `operating.reverse` refuses, a route no longer in the code among them.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    why = _why(store, caller, (DELIVERY, str(read.id)), "reversing a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        try:
            operating.reverse(tx, read.id, why)
        except RouteNotInCodeError:
            raise _route_gone("reversed") from None


def reverse_again(store: Store, caller: Caller, read: DeliveryRead) -> None:
    """Tries the stuck undo of the delivery again with fresh tries, saying why, for an operator or above.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError`, `ChangedBySomeoneElseError`,
    and `OperationRefusedError` for a delivery that is no stuck undo, or one being delivered.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    why = _why(store, caller, (DELIVERY, str(read.id)), "trying an undo again")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        operating.reverse_again(tx, read.id, why)


def give_up_reverse(store: Store, caller: Caller, read: DeliveryRead) -> None:
    """Gives up the stuck undo of the delivery, saying why, for an operator or above: it is applied again.

    The destination may be left half undone, and the delivery's reason says so. Raises as
    `reverse_again` does.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    why = _why(store, caller, (DELIVERY, str(read.id)), "giving up an undo")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        operating.give_up_reverse(tx, read.id, why)


def _route_gone(done: str) -> OperationRefusedError:
    """The refusal of a move of a delivery whose route the code no longer declares, as the ledger's other refusals are."""
    return OperationRefusedError(
        f"the delivery's route is no longer in the code, so it can't be {done}; install a version that declares it"
    )


def cross_reference(store: Store, caller: Caller, route: str, key: str) -> CrossReference:
    """The key's id at the destination on the route, with the delivery that set it; for an operator or above.

    Raises `NotFoundError` when the code declares no route `route`, or it holds no id of the key.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        found = resending.cross_reference(tx, route_in_code(tx, route).id, key)
    if found is None:
        raise NotFoundError
    return found


def correct_cross_reference(store: Store, caller: Caller, read: CrossReferenceRead, dest_id: str) -> CrossReference:
    """Corrects the key's id at the destination to `dest_id`, saying why, for an operator or above; gives it now.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError` when the code declares no
    such route, and `ChangedBySomeoneElseError` when the row read is no longer the route's
    reference of the key, or no longer at the row version read.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    _why(store, caller, (CROSS_REFERENCE, ""), "correcting an id at the destination")
    with store.transaction(caller.context) as tx:
        route_id = route_in_code(tx, read.route).id
        at = ReferenceRead(read.id, read.row_version)
        return resending.correct_cross_reference(tx, route_id, read.key, dest_id, read=at)
