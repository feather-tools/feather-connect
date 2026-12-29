"""Forced deliveries: records a force push found unchanged, sent again to the routes ticked (sync-by-id, decision 4; ADR 0060).

`add_forced` makes one per route and slice, listing its keys in `fcon.forced_record`, audited. Its
commit is the dataset's last, so it goes after every delivery already made in the slice. It sends
no copy kept when it was made: `forced_keys` and `current_copies` give the sender each key's
record as the hub holds it when it is sent, from the version that last changed it, with that
version's commit, so the guard leaves out what a route holds newer and a record gone meanwhile is
left out (`sending`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.routes import Route
from fcon_server.store.tables import FORCED_RECORD
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Commit:
    """The dataset's last commit."""

    last_commit_number: int


_LAST_COMMIT = """
    SELECT last_commit_number FROM fcon.dataset_progress WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
"""


def add_forced(  # noqa: PLR0913  # the force push, its dataset, routes, slice and keys
    tx: Transaction,
    request_id: UUID,
    dataset_id: UUID,
    routes: Sequence[Route],
    partition_id: UUID,
    keys: Sequence[str],
) -> list[UUID]:
    """Makes a forced delivery of the keys of the slice for each route, for the force push `request_id`; gives them.

    The route-and-slice locks are taken first.

    Its commit is the dataset's last: every delivery made in the slice before is at or below it,
    and a forced one made later has a later id, so it goes after them all.
    """
    progress = tx.fetch_one(_Commit, _LAST_COMMIT, {"dataset_id": dataset_id})
    commit = 0 if progress is None else progress.last_commit_number
    lock_slices(tx, [(each.id, partition_id) for each in routes])
    made: list[UUID] = []
    for each in routes:
        delivery_id = add_delivery(
            tx, dataset_id, each, NewDelivery(partition_id, None, commit, "forced", "records", reason="force push")
        )
        if delivery_id is None:  # pragma: no cover - a forced delivery has no unique rule
            continue
        for key in keys:
            tx.insert(FORCED_RECORD, {"delivery_id": delivery_id, "sync_request_id": request_id, "key": key})
        made.append(delivery_id)
    return made


@dataclass(frozen=True)
class _Key:
    """A key a forced delivery lists."""

    key: str


_KEYS = (
    "SELECT key FROM fcon.forced_record WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s ORDER BY key"
)


def forced_keys(tx: Transaction, delivery_id: UUID) -> list[str]:
    """The keys the forced delivery lists, in key order: its blocks are cut from them, so they never shift."""
    return [row.key for row in tx.fetch_all(_Key, _KEYS, {"delivery_id": delivery_id})]


@dataclass(frozen=True)
class Copy:
    """Where a present record's current copy is: the version that last changed it, its number, state and commit."""

    key: str
    version_id: UUID
    number: int | None
    state: str
    commit_number: int


_COPIES = """
    SELECT s.key, v.id AS version_id, v.number, v.state, v.commit_number
    FROM fcon.record_state s
    JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.changed_version_id
    WHERE s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s AND s.key = ANY(%(keys)s) AND s.is_present
        AND (%(partition_id)s::uuid IS NULL OR v.partition_id = %(partition_id)s)
    ORDER BY s.key
"""


def current_copies(
    tx: Transaction, dataset_id: UUID, keys: Sequence[str], partition_id: UUID | None = None
) -> list[Copy]:
    """Where each of the keys' records present now has its current copy, in key order; a record gone is left out.

    Given `partition_id`, a record whose current copy is in another slice is left out too: it moved
    there since, and the move's own delivery carries it under that slice (#207 round 7).
    """
    return tx.fetch_all(Copy, _COPIES, {"dataset_id": dataset_id, "keys": list(keys), "partition_id": partition_id})
