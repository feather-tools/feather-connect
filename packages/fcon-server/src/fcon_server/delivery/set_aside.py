"""Setting a record aside on a route, and giving back the records a released delivery did not send (rounds 9 to 11).

A route has at most one open set-aside row per key (a unique index): setting aside a key that
already has one reuses it, with the new reason and record, when the new record's commit is not
older; an older one leaves the row and counts as replaced (round 12). A `released` delivery that ends without being applied
(skipped, superseded, lost) gives its records back: the set-aside records it was retrying are open
again (of it and an open row of its key since, the older is replaced); the waiting records it carried are set aside ("skipped"), or replaced when a restart skips it.
"""

from collections.abc import Collection
from dataclasses import asdict, dataclass
from uuid import UUID

from fcon_server.store.tables import SET_ASIDE_RECORD, WAITING_RECORD
from fcon_server.store.transaction import Transaction

GIVEN_BACK = "released delivery skipped"


@dataclass(frozen=True)
class Record:
    """A record to set aside: its route and dataset, where it is kept, its key, why, and the delivery it came in."""

    dataset_id: UUID
    route_id: UUID
    version_id: UUID | None
    block_number: int
    row_index: int
    key: str
    reason_kind: str
    reason: str
    delivery_id: UUID
    commit_number: int


@dataclass(frozen=True)
class _Row:
    """A row to change: its id and row version."""

    id: UUID
    row_version: int


@dataclass(frozen=True)
class _Open:
    """The key's open row on the route, and the commit of the record it points to."""

    id: UUID
    row_version: int
    commit_number: int


# Its record's commit: its version's, else the delivery's that set it aside.
_OPEN = """
    SELECT s.id, s.row_version, coalesce(v.commit_number, d.commit_number, 0) AS commit_number
    FROM fcon.set_aside_record s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    WHERE s.tenant_id = %(tenant_id)s AND s.route_id IS NOT DISTINCT FROM %(route_id)s AND s.key = %(key)s
        AND s.state = 'open'
    FOR UPDATE OF s
"""


def set_aside(tx: Transaction, record: Record) -> bool:
    """Sets the record aside on its route; gives False when the key's open row there holds a newer record.

    Inserted unless the open row is there (`ON CONFLICT DO NOTHING`, which waits for a racing
    insert to commit); then that row is taken, and updated unless its record is newer.
    """
    values = {name: value for name, value in asdict(record).items() if name != "commit_number"}
    while tx.insert_if_absent(SET_ASIDE_RECORD, {**values, "state": "open"}) is None:
        found = tx.fetch_one(_Open, _OPEN, {"route_id": record.route_id, "key": record.key})
        if found is None:  # pragma: no cover - the open row left open between the two statements
            continue
        if found.commit_number > record.commit_number:
            return False
        tx.update(SET_ASIDE_RECORD, {"id": found.id}, values, found.row_version)
        return True
    return True


@dataclass(frozen=True)
class _Retrying:
    """A set-aside record a released delivery was retrying."""

    id: UUID
    route_id: UUID | None
    key: str
    row_version: int
    commit_number: int


_RETRYING = """
    SELECT s.id, s.route_id, s.key, s.row_version, coalesce(v.commit_number, d.commit_number, 0) AS commit_number
    FROM fcon.set_aside_record s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    WHERE s.tenant_id = %(tenant_id)s AND s.released_delivery_id = %(delivery_id)s AND s.state = 'retrying'
    ORDER BY s.id FOR UPDATE OF s
"""


def replace_retried(tx: Transaction, delivery_id: UUID, keys: Collection[str]) -> None:
    """Closes as replaced the set-aside records of these keys that the released delivery sends again: each now waits.

    What becomes of the waiting record says the rest, so none is left retrying (approval-gate, decision 7).
    """
    for row in tx.fetch_all(_Retrying, _RETRYING, {"delivery_id": delivery_id}):
        if row.key in keys:
            tx.update(SET_ASIDE_RECORD, {"id": row.id}, {"state": "replaced"}, row.row_version)


@dataclass(frozen=True)
class _Key:
    """A record's key."""

    key: str


_REJECTED = """
    SELECT key FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND released_delivery_id = %(delivery_id)s AND state = 'retrying'
        AND reason_kind = 'rejected'
"""


def rejected_keys(tx: Transaction, delivery_id: UUID) -> set[str]:
    """The keys of the records an approver rejected before that the released delivery sends again."""
    return {row.key for row in tx.fetch_all(_Key, _REJECTED, {"delivery_id": delivery_id})}


@dataclass(frozen=True)
class _Carried:
    """A waiting record a released delivery carried."""

    id: UUID
    route_id: UUID
    version_id: UUID | None
    block_number: int
    row_index: int
    key: str
    delivery_id: UUID
    row_version: int
    commit_number: int


_CARRIED = """
    SELECT w.id, w.route_id, w.version_id, w.block_number, w.row_index, w.key, d.id AS delivery_id, w.row_version,
        coalesce(v.commit_number, d.commit_number) AS commit_number
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.released_delivery_id = %(delivery_id)s AND w.state = 'released'
    ORDER BY w.id FOR UPDATE OF w
"""


def give_back(tx: Transaction, dataset_id: UUID, delivery_id: UUID, *, replaced: bool = False) -> None:
    """Gives back the records of a released delivery that ends unapplied; `replaced` when a restart ends it."""
    params = {"delivery_id": delivery_id}
    for row in tx.fetch_all(_Retrying, _RETRYING, params):
        other = tx.fetch_one(_Open, _OPEN, {"route_id": row.route_id, "key": row.key})
        if other is not None and other.commit_number < row.commit_number:  # the older of the two goes
            tx.update(SET_ASIDE_RECORD, {"id": other.id}, {"state": "replaced"}, other.row_version)
            other = None
        back = {"state": "open" if other is None else "replaced", "released_delivery_id": None}
        tx.update(SET_ASIDE_RECORD, {"id": row.id}, back, row.row_version)
    for row in tx.fetch_all(_Carried, _CARRIED, params):
        kept = False
        if not replaced:
            where = (row.route_id, row.version_id, row.block_number, row.row_index, row.key)
            kept = set_aside(tx, Record(dataset_id, *where, "skipped", GIVEN_BACK, row.delivery_id, row.commit_number))
        tx.update(WAITING_RECORD, {"id": row.id}, {"state": "set_aside" if kept else "replaced"}, row.row_version)
