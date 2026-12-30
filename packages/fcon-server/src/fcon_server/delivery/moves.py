"""An operator's moves of one delivery, from its page or the API: retry, skip and supersede (#209, point 12b).

Each takes the caller and the delivery as the page or the API read it (its id and row version),
checks who may, and makes the ledger's own move (`delivery.operating`), the one `fcon data` made,
only while the delivery is still at that version (convention 13). The caller's context names who
acted and carries the reason, which the audit records keep.

- `retry`: requeues the failed delivery's failed task, as the page's Retry and `fcon retry` do, in
  the transaction that checked the delivery's version; a failed delivery whose task did not fail
  (one `fcon data deliver` tried, with no task) waits again with fresh tries. Any other delivery is
  refused. A reason where the environment needs one (design decision 3).
- `skip` and `supersede` always need a reason: they stop the delivery for good. A missing one is
  refused and audited. One being tried again is skipped only between its tries (`operating.skip`).
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.api import runs
from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.delivery import ledger, operating
from fcon_server.delivery.acting import NeedsWhyError
from fcon_server.delivery.order import lock_slices
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import DELIVERY
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require


@dataclass(frozen=True)
class DeliveryRead:
    """A delivery as its page or the API read it: its id, and its row version."""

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


def _why(store: Store, caller: Caller, read: DeliveryRead, what: str) -> str:
    """The reason in the caller's context; raises `NeedsWhyError`, audited, when it gives none."""
    why = (caller.context.reason or "").strip()
    if not why:
        refused = NeedsWhyError(what)
        with store.transaction(caller.context) as tx:
            tx.refuse(DELIVERY, str(read.id), f"{refused}.")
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
    why = _why(store, caller, read, "skipping a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        return operating.skip(tx, read.id, why)


def supersede(store: Store, caller: Caller, read: DeliveryRead, by_id: UUID) -> None:
    """Supersedes the failed delivery by the later one `by_id` of its slice, saying why; for an operator or above.

    Raises `NeedsWhyError` without a reason (audited), `NotFoundError` for either delivery missing,
    `ChangedBySomeoneElseError`, and what `operating.supersede` refuses.
    """
    require(store, caller, Action.ACT_ON_DELIVERIES)
    _why(store, caller, read, "superseding a delivery")
    with store.transaction(caller.context) as tx:
        _held_as_read(tx, read)
        try:
            operating.supersede(tx, read.id, by_id)
        except LookupError:
            raise NotFoundError from None
