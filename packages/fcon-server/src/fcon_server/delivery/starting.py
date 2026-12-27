"""A route's starting point: the snapshot as of the dataset's last commit (design decision 6, ADR 0034, eight rounds).

`start_route` runs in the transaction that records a route new to its dataset (`added`, from
`fcon_server.catalog.recording`) or that switches a route on again (`restarted`, from
`fcon_server.catalog.operator_settings`). It takes the dataset's progress row lock (the row made
when absent), which a seal takes before it reads the routes, so a seal either commits before the
start (and its commit is in the start's) or sees the route (and makes its delivery after it). Then
the route-and-slice locks, sorted. A restart withdraws the route's open holds, skips its waiting,
held and failed deliveries ("restarted from the current state") and marks its waiting records
replaced; a slice given a new starting delivery has those that waited for their parent replaced, or they
would go twice. Each slice with a sealed version gets a `starting` delivery of its state as of the last
commit, pinned (an open one already standing there is the one); a `route_start` row records it.
A route switched off starts nothing.
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_server.delivery import kept, ledger
from fcon_server.delivery.ledger import Delivery, withdraw
from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.parents import release_ready_children
from fcon_server.delivery.routes import route
from fcon_server.delivery.set_aside import give_back
from fcon_server.store.tables import DATASET_PROGRESS, ROUTE_START, WAITING_RECORD
from fcon_server.store.transaction import Transaction

type StartReason = Literal["added", "restarted"]
RESTARTED = "restarted from the current state"


@dataclass(frozen=True)
class _Commit:
    """A dataset's last commit number, its progress row locked."""

    last_commit_number: int


_PROGRESS = """
    SELECT last_commit_number FROM fcon.dataset_progress
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s FOR UPDATE
"""


@dataclass(frozen=True)
class _Slice:
    """A slice's id."""

    partition_id: UUID


_SEALED_SLICES = """
    SELECT DISTINCT partition_id FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND state = 'sealed'
        AND commit_number <= %(commit_number)s
    ORDER BY partition_id
"""
_OPEN = (
    "SELECT"
    + ledger.DELIVERY_COLUMNS
    + """FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND state IN ('waiting', 'held', 'failed')
    ORDER BY id"""
)


@dataclass(frozen=True)
class _Row:
    """A row to change, with its version."""

    id: UUID
    row_version: int


@dataclass(frozen=True)
class _Waiting:
    """A waiting record to replace, with its version, and the block that keeps its change, if one does."""

    id: UUID
    row_version: int
    kept_block_id: UUID | None


_OPEN_HOLDS = """
    SELECT id, row_version FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND state = 'waiting' ORDER BY id FOR UPDATE
"""
_WAITING = """
    SELECT id, row_version, kept_block_id FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND state = 'waiting' ORDER BY id FOR UPDATE
"""
_WAITING_FOR_PARENT = """
    SELECT w.id, w.row_version FROM fcon.waiting_record w
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.state = 'waiting'
        AND w.waits_for = 'parent' AND d.partition_id = %(partition_id)s
    ORDER BY w.id FOR UPDATE OF w
"""
_STANDING = """
    SELECT id, row_version FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = %(partition_id)s
        AND commit_number = %(commit_number)s AND kind = 'starting'
        AND state IN ('waiting', 'held', 'applying', 'failed', 'reversing')
"""


def start_route(tx: Transaction, route_id: UUID, reason: StartReason) -> int | None:
    """Starts the route from each slice's state as of its dataset's last commit; gives that commit.

    None, doing nothing, for a route switched off or whose dataset the catalog does not have.
    Raises `LookupError` for a route not in the code.
    """
    found = route(tx, route_id)
    if found.setting("on") != "on" or found.dataset_id is None:
        return None
    dataset_id = found.dataset_id
    tx.insert_if_absent(DATASET_PROGRESS, {"dataset_id": dataset_id})
    progress = tx.fetch_one(_Commit, _PROGRESS, {"dataset_id": dataset_id})
    commit = 0 if progress is None else progress.last_commit_number
    params = {"dataset_id": dataset_id, "commit_number": commit}
    slices = [row.partition_id for row in tx.fetch_all(_Slice, _SEALED_SLICES, params)]
    open_deliveries = tx.fetch_all(Delivery, _OPEN, {"route_id": route_id}) if reason == "restarted" else []
    lock_slices(tx, [(route_id, slice_id) for slice_id in [*slices, *(d.partition_id for d in open_deliveries)]])
    if reason == "restarted":
        _clear_old_work(tx, route_id, [delivery.id for delivery in open_deliveries])
    for slice_id in slices:
        standing = tx.fetch_one(
            _Row, _STANDING, {"route_id": route_id, "partition_id": slice_id, "commit_number": commit}
        )
        if standing is None:
            _replace_waiting_for_parent(tx, route_id, slice_id)
            add_delivery(tx, dataset_id, found, NewDelivery(slice_id, None, commit, "starting", "state"))
    # What an open starting delivery took out, when the parent came while this route was away.
    release_ready_children(tx, route_id)
    tx.insert(ROUTE_START, {"route_id": route_id, "dataset_id": dataset_id, "as_of_commit": commit, "reason": reason})
    return commit


def _replace_waiting_for_parent(tx: Transaction, route_id: UUID, slice_id: UUID) -> None:
    """Replaces the slice's records still waiting for their parent from before the route left: its new state has them.

    Only as that state's delivery is made: one standing already has taken them out, and never sends them.
    """
    for record in tx.fetch_all(_Row, _WAITING_FOR_PARENT, {"route_id": route_id, "partition_id": slice_id}):
        tx.update(WAITING_RECORD, {"id": record.id}, {"state": "replaced"}, record.row_version)


def _clear_old_work(tx: Transaction, route_id: UUID, delivery_ids: list[UUID]) -> None:
    """A restart's clearing: the route's open holds withdrawn, its open deliveries skipped, its waiting records replaced."""
    for hold in tx.fetch_all(_Row, _OPEN_HOLDS, {"route_id": route_id}):
        withdraw(tx, hold.id, hold.row_version, RESTARTED)
    for delivery_id in delivery_ids:
        delivery = ledger.read(tx, delivery_id, held=True)
        if delivery.state not in {"waiting", "held", "failed"}:  # a sender ended it since it was listed
            continue
        give_back(tx, delivery.dataset_id, delivery.id, replaced=True)
        ledger.move(tx, delivery, "skipped", {"reason": RESTARTED})
    waiting = tx.fetch_all(_Waiting, _WAITING, {"route_id": route_id})
    for record in waiting:
        tx.update(WAITING_RECORD, {"id": record.id}, {"state": "replaced"}, record.row_version)
    kept.drop_decided(tx, [record.kept_block_id for record in waiting])
