"""An operator's moves of set-aside records and cross-references (design decisions 8 and 9).

- `resend`: an open set-aside record is sent again, in a `released` delivery of its own; the
  record is `retrying` until that delivery answers for it (`settle_retried`): resolved when the
  destination takes it, open again, with the new reason, when it refuses it.
- `dismiss`: an open set-aside record is closed, saying why.
- `close_delivered` and `close_unanswered`: a record the route has taken at its version since is closed
  as already delivered, and one a released delivery that ended sent nothing for, as such; so none is
  offered to be sent twice, and none is left retrying (#202 item 10).
- `cross_reference` and `correct_cross_reference`: the destination's id of a key is read, and
  corrected in the row read, at its row version, saying why; the audit record keeps the old one.

Each takes the caller's transaction, whose context carries the operator and the reason.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.routes import route
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import CROSS_REFERENCE, SET_ASIDE_RECORD
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _SetAside:
    """A set-aside record, with its route, its record's slice and commit."""

    id: UUID
    dataset_id: UUID
    route_id: UUID | None
    key: str
    state: str
    row_version: int
    partition_id: UUID | None
    commit_number: int | None


_SET_ASIDE = """
    SELECT s.id, s.dataset_id, s.route_id, s.key, s.state, s.row_version, coalesce(v.partition_id, d.partition_id)
        AS partition_id, coalesce(v.commit_number, d.commit_number) AS commit_number
    FROM fcon.set_aside_record s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    WHERE s.tenant_id = %(tenant_id)s AND s.id = %(id)s
    FOR UPDATE OF s
"""


def _open(tx: Transaction, set_aside_id: UUID) -> _SetAside:
    """The open set-aside record, locked; raises `LookupError`, or `OperationRefusedError` for one not open."""
    found = tx.fetch_one(_SetAside, _SET_ASIDE, {"id": set_aside_id})
    if found is None:
        raise LookupError(f"no set-aside record {set_aside_id}")
    if found.state != "open":
        raise OperationRefusedError(f"the set-aside record of {found.key} is {found.state}, not open")
    return found


def resend(tx: Transaction, set_aside_id: UUID) -> UUID:
    """Sends the open set-aside record again, in a released delivery of its own; gives that delivery.

    Raises `OperationRefusedError` for a record set aside at read, which has no route to go to.
    """
    found = _open(tx, set_aside_id)
    if found.route_id is None or found.partition_id is None or found.commit_number is None:
        raise OperationRefusedError(f"the record {found.key} was set aside at read: it has no route to be sent to")
    new = NewDelivery(found.partition_id, None, found.commit_number, "released", "records")
    made = add_delivery(tx, found.dataset_id, route(tx, found.route_id), new)
    if made is None:  # pragma: no cover - a released delivery has no unique rule
        raise OperationRefusedError("the delivery was not made")
    values = {"state": "retrying", "released_delivery_id": made}
    tx.update(SET_ASIDE_RECORD, {"id": found.id}, values, found.row_version)
    return made


def dismiss(tx: Transaction, set_aside_id: UUID, reason: str) -> None:
    """Closes the open set-aside record as dismissed, saying why."""
    found = _open(tx, set_aside_id)
    tx.update(SET_ASIDE_RECORD, {"id": found.id}, {"state": "dismissed", "reason": reason}, found.row_version)


@dataclass(frozen=True)
class _Retrying:
    """A set-aside record a released delivery is retrying."""

    id: UUID
    key: str
    row_version: int


_RETRYING = """
    SELECT id, key, row_version FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND released_delivery_id = %(delivery_id)s AND state = 'retrying'
        AND key = ANY(%(keys)s)
    ORDER BY id FOR UPDATE
"""


def settle_retried(
    tx: Transaction, delivery_id: UUID, taken: Sequence[str], refused: Sequence[tuple[str, str]]
) -> set[str]:
    """Settles the set-aside records the released delivery retried: resolved when taken, open again when refused.

    `refused` holds each refused key with the reason; gives the keys it reopened, which are set
    aside no further.
    """
    reasons = dict(refused)
    keys = [*taken, *reasons]
    if not keys:
        return set()
    reopened: set[str] = set()
    for row in tx.fetch_all(_Retrying, _RETRYING, {"delivery_id": delivery_id, "keys": keys}):
        if row.key in reasons:
            values = {"state": "open", "reason": reasons[row.key], "released_delivery_id": None}
            reopened.add(row.key)
        else:
            values = {"state": "resolved"}
        tx.update(SET_ASIDE_RECORD, {"id": row.id}, values, row.row_version)
    return reopened


ALREADY_DELIVERED = "already delivered"
SENDS_NOTHING = "the route sends nothing for it"


@dataclass(frozen=True)
class _Row:
    """A set-aside record to close: its id and row version."""

    id: UUID
    row_version: int


# An open record of another delivery, at the commit the route has just taken its key at.
_DELIVERED = """
    SELECT s.id, s.row_version FROM fcon.set_aside_record s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    JOIN unnest(%(keys)s::text[], %(commits)s::bigint[]) AS t (key, commit_number) ON t.key = s.key
    WHERE s.tenant_id = %(tenant_id)s AND s.route_id = %(route_id)s AND s.state = 'open'
        AND s.delivery_id IS DISTINCT FROM %(delivery_id)s AND coalesce(v.commit_number, d.commit_number) = t.commit_number
    ORDER BY s.id FOR UPDATE OF s
"""
_UNANSWERED = """
    SELECT id, row_version FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND released_delivery_id = %(delivery_id)s AND state = 'retrying'
    ORDER BY id FOR UPDATE
"""


def close_delivered(tx: Transaction, route_id: UUID, delivery_id: UUID, taken: Mapping[str, int]) -> None:
    """Closes the route's open set-aside records of the keys the delivery took, each at its record's commit in `taken`.

    One set aside by the delivery itself stays: it may be another piece of the record.
    """
    if not taken:
        return
    params = {"route_id": route_id, "delivery_id": delivery_id, "keys": list(taken), "commits": list(taken.values())}
    for row in tx.fetch_all(_Row, _DELIVERED, params):
        tx.update(SET_ASIDE_RECORD, {"id": row.id}, {"state": "resolved", "reason": ALREADY_DELIVERED}, row.row_version)


def close_unanswered(tx: Transaction, delivery_id: UUID) -> None:
    """Closes what the released delivery, ending applied, still retries: its route sent nothing for it."""
    for row in tx.fetch_all(_Row, _UNANSWERED, {"delivery_id": delivery_id}):
        tx.update(SET_ASIDE_RECORD, {"id": row.id}, {"state": "resolved", "reason": SENDS_NOTHING}, row.row_version)


@dataclass(frozen=True)
class CrossReference:
    """A key's id at the destination on a route: its row's id, the delivery that set it, and its row version."""

    id: UUID
    key: str
    dest_id: str | None
    delivery_id: UUID
    row_version: int


@dataclass(frozen=True)
class ReferenceRead:
    """A cross-reference as an operator read it: its row's id and its row version."""

    id: UUID
    row_version: int


_COLUMNS = "SELECT id, key, destination_id AS dest_id, delivery_id, row_version FROM fcon.cross_reference"

# The key's first piece still there: the one an operator sees and corrects.
_REFERENCE = (
    _COLUMNS
    + """
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = %(key)s AND NOT is_deleted
    ORDER BY change_id LIMIT 1
"""
)

# The row read, only while it is still the route's reference of that key.
_READ_ROW = (
    _COLUMNS
    + """
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND route_id = %(route_id)s AND key = %(key)s AND NOT is_deleted
    FOR UPDATE
"""
)


def cross_reference(tx: Transaction, route_id: UUID, key: str) -> CrossReference | None:
    """The destination's id of the key on the route, or None when the route holds no cross-reference of it."""
    return tx.fetch_one(CrossReference, _REFERENCE, {"route_id": route_id, "key": key})


def correct_cross_reference(
    tx: Transaction, route_id: UUID, key: str, dest_id: str, *, read: ReferenceRead
) -> CrossReference:
    """Sets the destination's id of the key on the route in the row `read` names; gives it as it is now.

    The context's reason goes on the audit record. Raises `ChangedBySomeoneElseError` when that
    row is no longer the route's reference of the key (removed by a reverse, say, even if a later
    delivery made the key's reference again) or is at another row version.
    """
    found = tx.fetch_one(CrossReference, _READ_ROW, {"id": read.id, "route_id": route_id, "key": key})
    if found is None:
        raise ChangedBySomeoneElseError
    now = tx.update(CROSS_REFERENCE, {"id": found.id}, {"destination_id": dest_id}, read.row_version)
    return replace(found, dest_id=dest_id, row_version=now)
