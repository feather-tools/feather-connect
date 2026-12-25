"""Parent before child: a child route's record waits until its parent's record reached the parent route (decision 8).

A child route names its parent route and the field of its records holding the parent's key. A
parent's record has reached its route when the route's cross-reference of that key exists and
is not a tombstone.

- `split_children` (the sender, for a child block): the children whose parent is there go now;
  the rest wait, each in a waiting record.
- `children_to_release` and `release_children` (the parent side of `recording.block_done`):
  the children waiting for the keys the parent route just took go, as one `released` delivery
  per child route and slice.
- `release_ready_children` (each deliver run, and as a route comes back to the code): the route's
  waiting children whose parent is there.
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
from fcon_server.delivery.taking_out import keys_taken_out, take_out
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
    taken_out = keys_taken_out(tx, delivery.id, "parent")
    linked = [(change, key) for change, key in linked if change.key not in taken_out]
    waiting = [
        (change, {"parent_key": key, "parent_route_id": parent.id})
        for change, key in linked
        if key is not None and key not in present
    ]
    take_out(tx, delivery, "parent", waiting)
    return [change for change, key in linked if key is None or key in present]


_HAS_CHILDREN = """
    SELECT e.id FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    JOIN fcon.catalog_entry p ON p.tenant_id = %(tenant_id)s AND p.id = %(route_id)s
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'route'
        AND d.definition -> 'parent' ->> 'route' = p.name
    LIMIT 1
"""


def children_to_release(tx: Transaction, route_id: UUID, keys: Iterable[str]) -> list[str]:
    """Locks the keys a parent route is taking, when some route is its child; gives the keys locked.

    A child that left the code counts, by its last version: it may be coming back as this runs.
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
    w.id, w.route_id, d.id AS delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
    coalesce(v.commit_number, d.commit_number) AS commit_number, d.dataset_id, d.partition_id, w.parent_key
    FROM fcon.waiting_record w
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
"""
_WAITING_FOR = (
    "SELECT"
    + _CHILD_COLUMNS
    + """WHERE w.tenant_id = %(tenant_id)s AND w.parent_route_id = %(route_id)s AND w.parent_key = ANY(%(keys)s)
        AND w.waits_for = 'parent' AND w.state = 'waiting'
        AND EXISTS (
            SELECT FROM fcon.catalog_entry child
            WHERE child.tenant_id = %(tenant_id)s AND child.id = w.route_id AND child.is_in_code)
    ORDER BY w.id FOR UPDATE OF w"""
)


# Locked against the switch that would bring one back: it waits for this parent's block, then finds the
# parent there (`release_ready_children`); one that came first is waited for, and its children released.
_LOCK_ROUTES_AWAY = """
    SELECT child.id FROM fcon.catalog_entry child
    WHERE child.tenant_id = %(tenant_id)s AND NOT child.is_in_code AND EXISTS (
        SELECT FROM fcon.waiting_record w
        WHERE w.tenant_id = %(tenant_id)s AND w.route_id = child.id AND w.parent_route_id = %(route_id)s
            AND w.parent_key = ANY(%(keys)s) AND w.waits_for = 'parent' AND w.state = 'waiting')
    ORDER BY child.id FOR SHARE OF child
"""


def release_children(tx: Transaction, route_id: UUID, keys: list[str]) -> list[UUID]:
    """Releases the children waiting for these keys of the parent route, locked by `children_to_release`.

    Gives the released deliveries made: one per child route and slice. A child whose route left the
    code can't be sent, so it stays waiting rather than fail its parent's block (issue 179),
    until its route comes back (`fcon_server.delivery.starting`).
    """
    if not keys:
        return []
    params = {"route_id": route_id, "keys": keys}
    tx.execute(_LOCK_ROUTES_AWAY, params)
    return _release(tx, tx.fetch_all(_Child, _WAITING_FOR, params))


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
    """Releases the route's waiting children whose parent reached the parent route; gives the deliveries made.

    No key is locked, as a route may wait for very many: a parent arriving now releases its children itself.
    """
    found = route(tx, route_id)
    parent = None if found.parent_route is None else tx.fetch_one(_Id, _ROUTE_NAMED, {"name": found.parent_route})
    if parent is None:
        return []
    params = {"route_id": route_id, "parent_route_id": parent.id}
    waited = [row.parent_key for row in tx.fetch_all(_ParentKey, _KEYS_WAITED_FOR, params)]
    present = _present(tx, parent.id, waited)
    if not present:
        return []
    return _release(tx, tx.fetch_all(_Child, _READY, {**params, "keys": sorted(present)}))


# Not while the parent waits for approval, or was approved and is not sent yet: by itself, or somewhere in
# a delivery that waits as one, or behind it, which no row says.
_PARENT_NOT_ON_ITS_WAY = """
        AND NOT EXISTS (
            SELECT FROM fcon.waiting_record p
            LEFT JOIN fcon.delivery r ON r.tenant_id = %(tenant_id)s AND r.id = p.released_delivery_id
            WHERE p.tenant_id = %(tenant_id)s AND p.route_id = w.parent_route_id AND p.key = w.parent_key
                AND p.waits_for IN ('approval', 'earlier')
                AND (p.state = 'waiting' OR (p.state = 'released' AND r.state IN ('waiting', 'applying'))))
        AND NOT EXISTS (
            SELECT FROM fcon.delivery h
            WHERE h.tenant_id = %(tenant_id)s AND h.route_id = w.parent_route_id AND (h.state = 'held'
                OR (h.state IN ('waiting', 'applying') AND EXISTS (
                    SELECT FROM fcon.hold o
                    WHERE o.tenant_id = %(tenant_id)s AND o.delivery_id = h.id AND o.kind = 'delivery'))))
"""
_EXPIRED = (
    "SELECT"
    + _CHILD_COLUMNS
    + """WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.waits_for = 'parent'
        AND w.state = 'waiting' AND w.created_at < statement_timestamp() - %(limit)s"""
    + _PARENT_NOT_ON_ITS_WAY
    + """    ORDER BY w.id FOR UPDATE OF w"""
)


def expire_waiting_children(tx: Transaction, route_id: UUID) -> int:
    """Sets aside as "parent missing" the route's children waiting longer than its `parent-wait-limit`; gives how many.

    A child whose parent waits for approval keeps waiting for it (approval-gate, decision 7); while a
    whole delivery of the parent route waits, so does every child, since the parent may be in it.
    """
    limit = route(tx, route_id).length("parent-wait-limit")
    expired = tx.fetch_all(_Child, _EXPIRED, {"route_id": route_id, "limit": limit})
    for child in expired:
        set_aside_waiting(tx, child.dataset_id, child.waiting(), "parent_missing", f"parent {child.parent_key} missing")
    return len(expired)
