"""Parent before child: a child route's record waits until its parent's record reached the parent route (decision 8).

A child route names its parent route and the field of its records holding the parent's key. A
parent's record has reached its route when the route's cross-reference of that key exists and
is not a tombstone.

- `split_children` (the sender, for a child block): the children whose parent is there go now;
  the rest wait, each in a waiting record.
- `children_to_release` and `release_children` (the parent side of `recording.block_done`):
  the children waiting for the keys the parent route just took go, as one `released` delivery
  per child route and slice.
- `release_ready_children` (each deliver run): the route's waiting children whose parent is there.
- `expire_waiting_children` (each deliver run): children waiting longer than the route's
  `parent-wait-limit`, by the database's clock, are set aside as "parent missing", naming the key.

Both sides take a transaction lock per parent route and parent key, sorted, with the tenant in
its key, before they look: a parent applied just before a child is seen by it, and one applied
just after finds the child's waiting row (design point 4).
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery.order import Started
from fcon_server.delivery.releasing import Waiting, release, set_aside_waiting
from fcon_server.delivery.routes import route
from fcon_server.delivery.sending import Change, running_delivery
from fcon_server.store.tables import DELIVERY, WAITING_RECORD
from fcon_server.store.transaction import Transaction

PARENT_LOCK_CLASS = 37  # the advisory lock class of per-parent-key locks; route-and-slice locks' is 36
_LOCK = """
    SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(route_id)s::text || ':' || %(key)s))
"""


def _lock_keys(tx: Transaction, parent_route_id: UUID, keys: Iterable[str]) -> list[str]:
    """Takes the lock of each parent key on the parent route, sorted; gives the keys."""
    locked = sorted(set(keys))
    for key in locked:
        tx.execute(_LOCK, {"lock_class": PARENT_LOCK_CLASS, "route_id": parent_route_id, "key": key})
    return locked


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_ROUTE_NAMED = """
    SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'route' AND name = %(name)s
"""


@dataclass(frozen=True)
class _Key:
    """A key."""

    key: str


_PRESENT = """
    SELECT DISTINCT key FROM fcon.cross_reference
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = ANY(%(keys)s) AND NOT is_deleted
"""


def _present(tx: Transaction, parent_route_id: UUID, keys: list[str]) -> set[str]:
    """The keys whose record has reached the parent route, tombstones aside."""
    return {row.key for row in tx.fetch_all(_Key, _PRESENT, {"route_id": parent_route_id, "keys": keys})}


def _parent_key(change: Change, link_field: str) -> str | None:
    """The change's parent's key, or None for a delete or a record that names no parent."""
    value = change.fields.get(link_field)
    return None if change.op == "delete" or value is None else str(value)


@dataclass(frozen=True)
class _Count:
    """A delivery's count of records waiting for a parent, and its row version."""

    waiting_for_parent: int
    row_version: int


@dataclass(frozen=True)
class _Where:
    """Where a waiting record points: its block and row."""

    block_number: int
    row_index: int


_TAKEN_OUT = """
    SELECT block_number, row_index FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND waits_for = 'parent'
"""


def _taken_out(tx: Transaction, delivery_id: UUID) -> set[tuple[int, int]]:
    """The records an earlier attempt of the delivery took out to wait for a parent, by block and row."""
    return {(row.block_number, row.row_index) for row in tx.fetch_all(_Where, _TAKEN_OUT, {"delivery_id": delivery_id})}


def split_children(tx: Transaction, attempt: Started, changes: Sequence[Change]) -> list[Change]:
    """The changes of a child block whose parent reached the parent route; the rest wait for it.

    For a route with no parent every change goes. A record taken out before, by an earlier attempt or
    as the delivery was judged, is neither taken out twice nor sent: it goes in the delivery its
    parent releases, even when that parent came meanwhile. Checked as every sender's service is.
    """
    delivery = running_delivery(tx, attempt)
    found = route(tx, delivery.route_id)
    parent = None if found.parent_route is None else tx.fetch_one(_Id, _ROUTE_NAMED, {"name": found.parent_route})
    if parent is None or found.link_field is None:
        return list(changes)
    linked = [(change, _parent_key(change, found.link_field)) for change in changes]
    keys = _lock_keys(tx, parent.id, [key for _, key in linked if key is not None])
    present = _present(tx, parent.id, keys)
    taken_out = _taken_out(tx, delivery.id)
    linked = [(change, key) for change, key in linked if (change.block_number, change.row_index) not in taken_out]
    going = [change for change, key in linked if key is None or key in present]
    waiting = [(change, key) for change, key in linked if key is not None and key not in present]
    for change, key in waiting:
        tx.insert(
            WAITING_RECORD,
            {
                "route_id": delivery.route_id,
                "delivery_id": delivery.id,
                "version_id": delivery.version_id,
                "block_number": change.block_number,
                "row_index": change.row_index,
                "key": change.key,
                "waits_for": "parent",
                "parent_key": key,
                "parent_route_id": parent.id,
                "state": "waiting",
            },
        )
    if waiting:
        now = tx.fetch_one(
            _Count,
            "SELECT waiting_for_parent, row_version FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery.id},
        )
        if now is None:  # pragma: no cover - the delivery is locked by this transaction
            raise LookupError(delivery.id)
        tx.update(
            DELIVERY,
            {"id": delivery.id},
            {"waiting_for_parent": now.waiting_for_parent + len(waiting)},
            now.row_version,
        )
    return going


_HAS_CHILDREN = """
    SELECT e.id FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    JOIN fcon.catalog_entry p ON p.tenant_id = %(tenant_id)s AND p.id = %(route_id)s
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code
        AND d.definition -> 'parent' ->> 'route' = p.name
    LIMIT 1
"""


def children_to_release(tx: Transaction, route_id: UUID, keys: Iterable[str]) -> list[str]:
    """Locks the keys a parent route is taking, when some route is its child; gives the keys locked.

    Taken before the parent's cross-references are written, as the lock order says.
    """
    if tx.fetch_one(_Id, _HAS_CHILDREN, {"route_id": route_id}) is None:
        return []
    return _lock_keys(tx, route_id, keys)


@dataclass(frozen=True)
class _Child:
    """A waiting child, with its dataset and slice, and its record's commit."""

    id: UUID
    route_id: UUID
    delivery_id: UUID
    version_id: UUID | None
    block_number: int
    row_index: int
    key: str
    row_version: int
    commit_number: int
    dataset_id: UUID
    partition_id: UUID
    parent_key: str

    def waiting(self) -> Waiting:
        """The child as releasing or setting aside takes it."""
        return Waiting(
            self.id,
            self.route_id,
            self.delivery_id,
            self.version_id,
            self.block_number,
            self.row_index,
            self.key,
            self.row_version,
            self.commit_number,
        )


_CHILD_COLUMNS = """
    w.id, w.route_id, w.delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
    coalesce(v.commit_number, d.commit_number) AS commit_number, d.dataset_id, d.partition_id, w.parent_key
    FROM fcon.waiting_record w
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = w.delivery_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
"""
_WAITING_FOR = (
    "SELECT"
    + _CHILD_COLUMNS
    + """WHERE w.tenant_id = %(tenant_id)s AND w.parent_route_id = %(route_id)s AND w.parent_key = ANY(%(keys)s)
        AND w.waits_for = 'parent' AND w.state = 'waiting'
    ORDER BY w.id FOR UPDATE OF w"""
)


def release_children(tx: Transaction, route_id: UUID, keys: list[str]) -> list[UUID]:
    """Releases the children waiting for these keys of the parent route, locked by `children_to_release`.

    Gives the released deliveries made: one per child route and slice.
    """
    if not keys:
        return []
    return _release(tx, tx.fetch_all(_Child, _WAITING_FOR, {"route_id": route_id, "keys": keys}))


def _release(tx: Transaction, children: Sequence[_Child]) -> list[UUID]:
    """Makes one released delivery of the children per child route and slice; gives them."""
    groups: dict[tuple[UUID, UUID, UUID], list[Waiting]] = defaultdict(list)
    for child in children:
        groups[child.route_id, child.dataset_id, child.partition_id].append(child.waiting())
    made = [
        release(tx, dataset_id, partition_id, records, "records")
        for (_, dataset_id, partition_id), records in sorted(groups.items())
    ]
    return [each for each in made if each is not None]


@dataclass(frozen=True)
class _ParentKey:
    """A parent key a route's children wait for."""

    parent_key: str


_KEYS_WAITED_FOR = """
    SELECT DISTINCT parent_key FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND waits_for = 'parent' AND state = 'waiting'
        AND parent_route_id = %(parent_route_id)s
"""
_READY = (
    "SELECT"
    + _CHILD_COLUMNS
    + """WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.parent_route_id = %(parent_route_id)s
        AND w.parent_key = ANY(%(keys)s) AND w.waits_for = 'parent' AND w.state = 'waiting'
    ORDER BY w.id FOR UPDATE OF w"""
)


def release_ready_children(tx: Transaction, route_id: UUID) -> list[UUID]:
    """Releases the route's waiting children whose parent reached the parent route; gives the deliveries made."""
    found = route(tx, route_id)
    parent = None if found.parent_route is None else tx.fetch_one(_Id, _ROUTE_NAMED, {"name": found.parent_route})
    if parent is None:
        return []
    params = {"route_id": route_id, "parent_route_id": parent.id}
    waited = [row.parent_key for row in tx.fetch_all(_ParentKey, _KEYS_WAITED_FOR, params)]
    present = _present(tx, parent.id, _lock_keys(tx, parent.id, waited))
    if not present:
        return []
    return _release(tx, tx.fetch_all(_Child, _READY, {**params, "keys": sorted(present)}))


_EXPIRED = (
    "SELECT"
    + _CHILD_COLUMNS
    + """WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.waits_for = 'parent'
        AND w.state = 'waiting' AND w.created_at < statement_timestamp() - %(limit)s
    ORDER BY w.id FOR UPDATE OF w"""
)


def expire_waiting_children(tx: Transaction, route_id: UUID) -> int:
    """Sets aside as "parent missing" the route's children waiting longer than its `parent-wait-limit`; gives how many."""
    limit = route(tx, route_id).length("parent-wait-limit")
    expired = tx.fetch_all(_Child, _EXPIRED, {"route_id": route_id, "limit": limit})
    for child in expired:
        set_aside_waiting(tx, child.dataset_id, child.waiting(), "parent_missing", f"parent {child.parent_key} missing")
    return len(expired)
