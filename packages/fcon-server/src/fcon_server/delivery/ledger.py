"""A delivery's row and its moves: round 3's state machine of issue 31, and nothing else (design decision 5).

The approval gate added one move to that round's table: from applying to held, a delivery kept to
wait for an approver (approval-gate, design decision 3).

`move` checks every move against the table and writes it through `tx.update` at the row version
read, so a racing move gets "changed by someone else" (convention 13). Retry, skip, supersede,
hold, approve, reverse and loss are each one move of this table; the services that decide them
live beside it. With every move, as the design's reviews (rounds 2 to 4) say:

- to waiting or reversing: the tries count from the next attempt (`tries_from_attempt`), and the
  delivery gets its deliver task unless it has one open (engine-tasks, decision 5);
- from applying to applied: the delivery says when it was applied, which decides what may be reversed;
- out of held other than by a decision: its waiting hold is withdrawn (a decision closes it first);
- to a final state: a state delivery's own snapshot pin is let go, and those of its lookups
  (route-transforms, decision 4), and what was kept of it for an approver is deleted (`kept`);
- a released delivery ending unapplied: its records are given back (`set_aside.give_back`, round 9).

One move is outside the table: applying back to waiting while the delivery's deliver task waits
for its budget (`wait_for_budget`; call-budgets, #42 round 3), so no other caller, such as an
operator's retry, can make it.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_sdk.core.order import DONE_FOR_ORDERING
from fcon_server.data import lookups
from fcon_server.data.snapshot import unpin
from fcon_server.delivery import kept
from fcon_server.delivery.deliver_tasks import add_deliver_task, wake_next
from fcon_server.delivery.set_aside import give_back
from fcon_server.store.tables import DELIVERY, HOLD
from fcon_server.store.transaction import Transaction

type DeliveryKind = Literal["live", "starting", "catch_up", "moved_out", "replay", "released", "forced"]
type Content = Literal["changes", "state", "records", "kept"]
type DeliveryState = Literal[
    "waiting", "applying", "applied", "failed", "held", "skipped", "superseded", "reversing", "reversed", "lost"
]

# Round 3's table, round 4's two moves out of reversing (again, or given up), the approval gate's
# into held from applying, and an operator's skip of one tried again, between its tries (#209, the
# owner's answer of 30-Dec-2026; `operating.skip` refuses it while a try sends); any state but lost
# may also move to lost (its version is lost).
_MOVES: dict[str, frozenset[str]] = {
    "waiting": frozenset({"applying", "held", "skipped"}),
    "applying": frozenset({"applied", "failed", "held", "skipped"}),
    "failed": frozenset({"waiting", "held", "superseded", "skipped"}),
    "held": frozenset({"waiting", "skipped"}),
    "applied": frozenset({"reversing"}),
    "reversing": frozenset({"reversed", "reversing", "applied"}),
}
WITHDRAWN_BY = "system:fcon-ledger"  # who closes a hold no decision closed (round 6)
FINAL = frozenset({"applied", "skipped", "superseded", "reversed", "lost"})
_UNAPPLIED = frozenset({"skipped", "superseded", "lost"})  # a released delivery ending so gives back its records


@dataclass(frozen=True)
class Delivery:
    """The columns of a delivery's row the ledger's services use.

    `version_id` is None for a delivery that sends a slice's state, read as of `commit_number`;
    `block_size`, and a state's `block_count`, are None until its first attempt fixes them; its
    tries count from `tries_from_attempt`; `pin_id` is a state delivery's snapshot pin.
    """

    id: UUID
    route_id: UUID
    dataset_id: UUID
    partition_id: UUID
    version_id: UUID | None
    commit_number: int
    kind: DeliveryKind
    content: Content
    state: DeliveryState
    reason: str | None
    block_size: int | None
    block_count: int | None
    tries_from_attempt: int
    pin_id: UUID | None
    row_version: int


class StateMoveError(Exception):
    """A delivery asked to move between two states the table of moves does not join."""


def can_move(from_state: DeliveryState, to: DeliveryState) -> bool:
    """Whether the table of moves joins the two states."""
    return to in _MOVES.get(from_state, frozenset()) or (to == "lost" and from_state != "lost")


DELIVERY_COLUMNS = """
    id, route_id, dataset_id, partition_id, version_id, commit_number, kind, content, state, reason, block_size,
    block_count, tries_from_attempt, pin_id, row_version
"""
_READ = "SELECT" + DELIVERY_COLUMNS + "FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_READ_HELD = _READ + " FOR UPDATE"


def read(tx: Transaction, delivery_id: UUID, *, held: bool = False) -> Delivery:
    """The delivery `delivery_id`, its row locked until the transaction ends when `held`.

    Raises `LookupError` when the tenant has no such delivery.
    """
    found = tx.fetch_one(Delivery, _READ_HELD if held else _READ, {"id": delivery_id})
    if found is None:
        raise LookupError(f"no delivery {delivery_id}")
    return found


def move(tx: Transaction, delivery: Delivery, to: DeliveryState, values: Mapping[str, object] | None = None) -> int:
    """Moves the delivery to `to` with `values`, at the row version read, and gives the row's new version.

    A delivery that stops applying, or is done, wakes the next of its route and slice (`wake_next`).
    Raises `StateMoveError` for a move the table does not allow, and the store's
    `ChangedBySomeoneElseError` when the row moved since it was read.
    """
    if not can_move(delivery.state, to):
        raise StateMoveError(f"a delivery cannot move from {delivery.state} to {to}")
    moved: dict[str, object] = {"state": to, **(values or {})}
    if to in {"waiting", "reversing"}:
        moved["tries_from_attempt"] = _next_attempt(tx, delivery.id)
    if delivery.state == "applying" and to == "applied":
        moved["applied_at"] = tx.now()
    if delivery.state == "held":
        _withdraw_holds(tx, delivery.id)
    pin_id = delivery.pin_id if to in FINAL else None
    if pin_id is not None:
        moved["pin_id"] = None
    row_version = tx.update(DELIVERY, {"id": delivery.id}, moved, delivery.row_version)
    if to in {"waiting", "reversing"}:
        add_deliver_task(tx, delivery.route_id, delivery.id)
    if pin_id is not None:
        unpin(tx, delivery.dataset_id, pin_id)
    if to in FINAL:
        _let_go(tx, delivery, to)
    if delivery.state == "applying" or to in DONE_FOR_ORDERING:  # the next of its slice may go now (#254)
        wake_next(tx, delivery.route_id, delivery.partition_id)
    return row_version


def _let_go(tx: Transaction, delivery: Delivery, to: DeliveryState) -> None:
    """Lets go of what a delivery that ends as `to`, for good, kept to be sent; a released one's records are given back."""
    lookups.release(tx, lookups.of_delivery(delivery.id))
    if delivery.kind == "released" and to in _UNAPPLIED:
        give_back(tx, delivery.dataset_id, delivery.id)
    kept.drop_of_ended(tx, delivery.id)  # last, once the records it was released to send say what became of them


def wait_for_budget(tx: Transaction, delivery: Delivery) -> int:
    """Moves an applying delivery back to waiting, its deliver task waiting for its budget; gives the row's new version.

    Its tries are kept, unlike other moves to waiting: fresh tries at every budget wait would let
    a delivery failing between waits retry for ever (convention 19; adversarial round 1). Its
    task, parked in the same transaction, is its open one, so none is added. Raises `StateMoveError` for a delivery in
    any other state, and `ChangedBySomeoneElseError` when the row moved since it was read.
    """
    if delivery.state != "applying":
        raise StateMoveError(f"a {delivery.state} delivery cannot go back to waiting for its budget")
    return tx.update(DELIVERY, {"id": delivery.id}, {"state": "waiting"}, delivery.row_version)


@dataclass(frozen=True)
class _Number:
    """A number a query gives."""

    number: int


_LAST_ATTEMPT = """
    SELECT coalesce(max(number), 0) AS number FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
"""


def _next_attempt(tx: Transaction, delivery_id: UUID) -> int:
    """The number the delivery's next attempt will have."""
    last = tx.fetch_one(_Number, _LAST_ATTEMPT, {"delivery_id": delivery_id})
    return (last.number if last is not None else 0) + 1


@dataclass(frozen=True)
class _Hold:
    """A waiting hold of a delivery, locked."""

    id: UUID
    row_version: int


_WAITING_HOLDS = """
    SELECT id, row_version FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND kind = 'delivery' AND state = 'waiting'
    ORDER BY id FOR UPDATE
"""


def withdraw(tx: Transaction, hold_id: UUID, row_version: int, why: str) -> None:
    """Closes a waiting hold as withdrawn: what it held left it other than by a decision."""
    closed = {"state": "withdrawn", "decided_by": WITHDRAWN_BY, "decided_at": tx.now(), "reason": why}
    tx.update(HOLD, {"id": hold_id}, closed, row_version)


def _withdraw_holds(tx: Transaction, delivery_id: UUID) -> None:
    """Withdraws the delivery's waiting hold: it left held other than by a decision, which closes it first."""
    for hold in tx.fetch_all(_Hold, _WAITING_HOLDS, {"delivery_id": delivery_id}):
        withdraw(tx, hold.id, hold.row_version, "the delivery is no longer held")
