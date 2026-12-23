"""Deliveries made in the seal's transaction, after its commit number (design decisions 1, 2, 5 and 7).

`add_deliveries` is the seal's last step: the routes are read after the dataset's progress row
lock, so a route being added is either seen by this seal or starts from a commit that includes
it. Each version stored gets one `live` delivery per route in the code and on (a paused route
included), `ON CONFLICT DO NOTHING` on (route, version). A route that replaces whole slices gets
the slice's state, and the state of each slice a record moved out of (`moved_out`). Under the
route's `approval: every-delivery` (or `every-record`, whole until the worker judges it, #171) each delivery is made
held, with its hold. Under
`supersede-automatically: on` a version that holds everything (a complete one, or a state)
supersedes the route's failed deliveries of its slice, and its delivery is switched to the state.

A delivery that sends a state pins its commit in the snapshot until it is applied (adversarial
review 10); a superseded delivery names the one that superseded it.

Lock order (the design's adversarial review, point 6): after the seal's locks, the route-and-slice
locks, sorted, then delivery rows in id order. A failed delivery that moved meanwhile is skipped,
never "changed by someone else".
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.data.snapshot import pin, unpin
from fcon_server.data.versions import VersionKind
from fcon_server.delivery import ledger
from fcon_server.delivery.deliver_tasks import add_deliver_task
from fcon_server.delivery.ledger import Content, Delivery, DeliveryKind
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.routes import Route, routes_of
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DELIVERY, HOLD
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class Sealed:
    """A version a seal stored: its slice, its kind, its commit number and the slices its records moved from."""

    version_id: UUID
    partition_id: UUID
    kind: VersionKind
    commit_number: int
    moved_from: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class NewDelivery:
    """A delivery to make for a route: its slice, its version (None for a state), commit, kind and content.

    `reason` says why an operator made it; `replay_of_id` names the delivery a replay repeats.
    """

    partition_id: UUID
    version_id: UUID | None
    commit_number: int
    kind: DeliveryKind
    content: Content
    reason: str | None = None
    replay_of_id: UUID | None = None


def add_deliveries(tx: Transaction, dataset_id: UUID, sealed: Sequence[Sealed]) -> None:
    """Makes each route's deliveries of the versions a seal stored, inside the seal's transaction."""
    if not sealed:
        return
    routes = [route for route in routes_of(tx, dataset_id) if route.setting("on") == "on"]
    lock_slices(tx, [(route.id, partition_id) for route in routes for partition_id in _slices(route, sealed)])
    for route in routes:
        for version in sealed:
            _live(tx, dataset_id, route, version)
            if route.replaces_slices:
                for old in version.moved_from:
                    add_delivery(
                        tx, dataset_id, route, NewDelivery(old, None, version.commit_number, "moved_out", "state")
                    )


def _slices(route: Route, sealed: Sequence[Sealed]) -> list[UUID]:
    """Every slice the seal makes the route a delivery of."""
    return [
        partition_id
        for version in sealed
        for partition_id in (version.partition_id, *(version.moved_from if route.replaces_slices else ()))
    ]


def _live(tx: Transaction, dataset_id: UUID, route: Route, version: Sealed) -> None:
    """Adds the version's live delivery for the route, superseding the route's failed ones of the slice when it may.

    One made held supersedes nothing (round 8).

    It sends the slice's state when the route replaces slices, or when it supersedes a delivery.
    """
    content: Content = "state" if route.replaces_slices else "changes"
    holds_everything = version.kind == "complete" or content == "state"
    supersedes = route.setting("supersede-automatically") == "on" and not route.needs_approval
    failed = _failed(tx, route, version) if supersedes and holds_everything else []
    if failed:
        content = "state"
    new = NewDelivery(version.partition_id, version.version_id, version.commit_number, "live", content)
    delivery_id = add_delivery(tx, dataset_id, route, new)
    if delivery_id is None:  # pragma: no cover - a version is sealed once; the unique index is the backstop
        return
    for delivery in failed:
        reason = f"superseded by commit {version.commit_number}"
        ledger.move(tx, delivery, "superseded", {"reason": reason, "superseded_by_id": delivery_id})


_FAILED = (
    "SELECT"
    + ledger.DELIVERY_COLUMNS
    + """FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = %(partition_id)s
        AND state = 'failed' AND commit_number < %(commit_number)s
    ORDER BY id FOR UPDATE"""
)


def _failed(tx: Transaction, route: Route, version: Sealed) -> list[Delivery]:
    """The route's failed deliveries of the version's slice, before its commit, locked.

    Read `FOR UPDATE`: a row that moved meanwhile no longer matches, so it is skipped.
    """
    params = {"route_id": route.id, "partition_id": version.partition_id, "commit_number": version.commit_number}
    return tx.fetch_all(Delivery, _FAILED, params)


def pin_reason(delivery_id: UUID) -> str:
    """Why a state delivery pins its commit: it names the delivery, which lets the pin go when applied."""
    return f"delivery {delivery_id}"


def add_delivery(
    tx: Transaction, dataset_id: UUID, route: Route, new: NewDelivery, *, may_hold: bool = True
) -> UUID | None:
    """Adds the delivery unless a unique rule finds it there already; gives its id, or None.

    Held, with its hold, when the route needs approval and `may_hold` (not one a decided hold
    released); else waiting, with its deliver task (engine-tasks, decision 5). A state holds a
    snapshot pin of its own on its commit.
    """
    held = may_hold and route.needs_approval
    delivery_id = new_id()
    pin_id = pin(tx, dataset_id, new.commit_number, pin_reason(delivery_id)) if new.content == "state" else None
    key = tx.insert_if_absent(
        DELIVERY,
        {
            "id": delivery_id,
            "route_id": route.id,
            "dataset_id": dataset_id,
            "partition_id": new.partition_id,
            "version_id": new.version_id,
            "commit_number": new.commit_number,
            "kind": new.kind,
            "content": new.content,
            "state": "held" if held else "waiting",
            "reason": new.reason,
            "replay_of_id": new.replay_of_id,
            "package_version_id": route.package_version_id,
            "pin_id": pin_id,
        },
    )
    if key is None and pin_id is not None:
        unpin(tx, dataset_id, pin_id)
    if key is None:
        return None
    if not held:
        add_deliver_task(tx, route.id, delivery_id)
    else:
        tx.insert(
            HOLD,
            {
                "kind": "delivery",
                "route_id": route.id,
                "dataset_id": dataset_id,
                "delivery_id": delivery_id,
                "state": "waiting",
            },
        )
    return delivery_id
