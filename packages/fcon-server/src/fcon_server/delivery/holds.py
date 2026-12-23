"""Holds: a delivery, or some of its records, waiting for an approver (design decisions 7 and 9, nine rounds).

Only a caller with the approver grant decides, or lists (`require_hold_approver`). Deciding takes
the hold's row and closes it as approved or rejected, saying who and why; then:

- a delivery hold: approved, held → waiting with full tries; rejected, held → skipped with the
  reason, and a catch-up when it superseded another and is not a catch-up itself (rounds 9, 10);
- a records hold: approved, a `released` delivery of its records still waiting, at the highest of
  their commits (with none left it closes and sends nothing); rejected, each record set aside as
  "rejected".

`hold_records` takes records out of a delivery for per-record approval (the route's `approval`
setting `every-record`): one records hold per delivery.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from fcon_sdk.core.partitions import business_name
from fcon_server.delivery import ledger
from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.operating import catch_up_after, superseded_another
from fcon_server.delivery.order import Started, lock_slices
from fcon_server.delivery.routes import dataset_of, route
from fcon_server.delivery.sending import Change, running_delivery
from fcon_server.delivery.set_aside import Record, set_aside
from fcon_server.store.tables import DELIVERY, HOLD, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, require_hold_approver


class NoSuchHoldError(LookupError):
    """The tenant has no hold of this id."""


class HoldDecidedError(Exception):
    """The hold is no longer waiting: decided, or withdrawn."""


@dataclass(frozen=True)
class _Hold:
    """A hold's row, locked for its decision."""

    id: UUID
    kind: str
    route_id: UUID | None
    dataset_id: UUID
    delivery_id: UUID | None
    state: str
    row_version: int


_HOLD = """
    SELECT id, kind, route_id, dataset_id, delivery_id, state, row_version FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class Decided:
    """What a decision did: the hold's state now, and the delivery it made (a released one, or a catch-up), if any."""

    hold_id: UUID
    state: str
    made: UUID | None


def decide(store: Store, caller: Caller, hold_id: UUID, *, approve: bool, reason: str) -> Decided:
    """Approves or rejects the waiting hold, for an approver, saying why; the audit records keep the reason.

    Raises `NotAllowedError` or `GrantMissingError` (audited), `NoSuchHoldError`, or
    `HoldDecidedError` for a hold no longer waiting.
    """
    require_hold_approver(store, caller)
    with store.transaction(replace(caller.context, reason=reason)) as tx:
        found = tx.fetch_one(_Hold, _HOLD, {"id": hold_id})
        if found is None:
            raise NoSuchHoldError(f"no hold {hold_id}")
        if found.delivery_id is not None:
            delivery = ledger.read(tx, found.delivery_id)
            lock_slices(tx, [(delivery.route_id, delivery.partition_id)])
        hold = tx.fetch_one(_Hold, _HOLD + " FOR UPDATE", {"id": hold_id})
        if hold is None or hold.state != "waiting":
            raise HoldDecidedError(f"the hold {hold_id} is {found.state if hold is None else hold.state}")
        state = "approved" if approve else "rejected"
        closed = {"state": state, "decided_by": caller.context.actor, "decided_at": tx.now(), "reason": reason}
        tx.update(HOLD, {"id": hold.id}, closed, hold.row_version)
        if hold.kind == "delivery":
            made = _decide_delivery(tx, hold, approve=approve, reason=reason)
        else:
            made = _decide_records(tx, hold, approve=approve, reason=reason)
    return Decided(hold_id, state, made)


def _decide_delivery(tx: Transaction, hold: _Hold, *, approve: bool, reason: str) -> UUID | None:
    """Moves the held delivery on: waiting when approved; skipped when rejected, with a catch-up when it needs one."""
    if hold.delivery_id is None:  # pragma: no cover - a delivery hold names its delivery (a CHECK)
        raise NoSuchHoldError(f"the hold {hold.id} names no delivery")
    delivery = ledger.read(tx, hold.delivery_id, held=True)
    if approve:
        ledger.move(tx, delivery, "waiting")
        return None
    ledger.move(tx, delivery, "skipped", {"reason": reason})
    if delivery.kind != "catch_up" and superseded_another(tx, delivery.id):
        return catch_up_after(tx, delivery)
    return None


@dataclass(frozen=True)
class Waiting:
    """A waiting record as releasing or setting aside needs it: where it points, its key, its version's commit."""

    id: UUID
    route_id: UUID
    delivery_id: UUID
    version_id: UUID | None
    block_number: int
    row_index: int
    key: str
    row_version: int
    commit_number: int | None


_WAITING_OF_HOLD = """
    SELECT w.id, w.route_id, w.delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
        coalesce(v.commit_number, d.commit_number) AS commit_number
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = w.delivery_id
    WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = %(hold_id)s AND w.state = 'waiting'
    ORDER BY w.id FOR UPDATE OF w
"""


def _decide_records(tx: Transaction, hold: _Hold, *, approve: bool, reason: str) -> UUID | None:
    """Releases the hold's records still waiting into one delivery, or sets them aside as rejected."""
    records = tx.fetch_all(Waiting, _WAITING_OF_HOLD, {"hold_id": hold.id})
    if not records or hold.delivery_id is None:
        return None
    if not approve:
        for record in records:
            set_aside_waiting(tx, hold.dataset_id, record, "rejected", reason)
        return None
    delivery = ledger.read(tx, hold.delivery_id)
    return release(tx, delivery.dataset_id, delivery.partition_id, records, may_hold=False)


def release(
    tx: Transaction, dataset_id: UUID, partition_id: UUID, records: Sequence[Waiting], *, may_hold: bool
) -> UUID | None:
    """Makes one `released` delivery of the route's waiting records in the slice, at the highest of their commits.

    Its content is fixed now: the records are marked released by it, and a later release makes a
    new delivery (round 10). Of two copies of one key, only the newer goes; the older is replaced.
    """
    newest: dict[str, Waiting] = {}
    for record in sorted(records, key=lambda each: (each.commit_number or 0, each.id)):
        if (older := newest.get(record.key)) is not None:
            tx.update(WAITING_RECORD, {"id": older.id}, {"state": "replaced"}, older.row_version)
        newest[record.key] = record
    commit = max(record.commit_number or 0 for record in newest.values())
    new = NewDelivery(partition_id, None, commit, "released", "records")
    made = add_delivery(tx, dataset_id, route(tx, records[0].route_id), new, may_hold=may_hold)
    for record in newest.values():
        values = {"state": "released", "released_delivery_id": made}
        tx.update(WAITING_RECORD, {"id": record.id}, values, record.row_version)
    return made


def set_aside_waiting(tx: Transaction, dataset_id: UUID, record: Waiting, kind: str, reason: str) -> None:
    """Sets a waiting record aside on its route, with the reason's kind and text, always in a set-aside row.

    When the key's open row there holds a newer record, the waiting record is replaced instead (round 12).
    """
    where = (record.route_id, record.version_id, record.block_number, record.row_index, record.key)
    commit = record.commit_number or 0
    kept = set_aside(tx, Record(dataset_id, *where, kind, reason, record.delivery_id, commit))
    tx.update(WAITING_RECORD, {"id": record.id}, {"state": "set_aside" if kept else "replaced"}, record.row_version)


_RECORDS_HOLD = """
    SELECT id, kind, route_id, dataset_id, delivery_id, state, row_version FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND kind = 'records' AND state = 'waiting'
    FOR UPDATE
"""


@dataclass(frozen=True)
class _Counts:
    """A delivery's count of records waiting for approval, and its row version."""

    waiting_for_approval: int
    row_version: int


def hold_records(tx: Transaction, attempt: Started, changes: Sequence[Change]) -> UUID:
    """Takes the changes' records out of the delivery to wait for approval; gives the delivery's records hold.

    For a route whose approval is per record; the sender sends the rest. Checked as every sender's service is.
    """
    delivery = running_delivery(tx, attempt)
    hold = tx.fetch_one(_Hold, _RECORDS_HOLD, {"delivery_id": delivery.id})
    hold_id = (
        hold.id
        if hold is not None
        else UUID(
            str(
                tx.insert(
                    HOLD,
                    {
                        "kind": "records",
                        "route_id": delivery.route_id,
                        "dataset_id": delivery.dataset_id,
                        "delivery_id": delivery.id,
                        "state": "waiting",
                    },
                )["id"]
            )
        )
    )
    for change in changes:
        tx.insert(
            WAITING_RECORD,
            {
                "route_id": delivery.route_id,
                "delivery_id": delivery.id,
                "version_id": delivery.version_id,
                "block_number": change.block_number,
                "row_index": change.row_index,
                "key": change.key,
                "waits_for": "approval",
                "hold_id": hold_id,
                "state": "waiting",
            },
        )
    now = tx.fetch_one(
        _Counts,
        "SELECT waiting_for_approval, row_version FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
        {"id": delivery.id},
    )
    if now is None:  # pragma: no cover - the delivery is locked by this transaction
        raise LookupError(delivery.id)
    tx.update(
        DELIVERY,
        {"id": delivery.id},
        {"waiting_for_approval": now.waiting_for_approval + len(changes)},
        now.row_version,
    )
    return hold_id


@dataclass(frozen=True)
class HoldShown:
    """A hold as `fcon holds` lists it: its route, slice and version, state, who decided and why.

    Who decided is by name: a user's, or a token's and its user's ("ci of alice").
    """

    id: UUID
    kind: str
    route: str | None
    slice: str | None
    version: int | None
    state: str
    decided_by: str | None
    reason: str | None


@dataclass(frozen=True)
class _Listed:
    """A hold as the list's query reads it."""

    id: UUID
    kind: str
    route: str | None
    dataset_id: UUID
    values: dict[str, Any] | None
    labels: dict[str, str] | None
    version: int | None
    state: str
    decided_by: str | None
    reason: str | None


_LIST = """
    SELECT h.id, h.kind, e.name AS route, h.dataset_id, p."values", p.labels, v.number AS version, h.state,
        CASE WHEN u.name IS NULL THEN h.decided_by
            WHEN t.name IS NULL THEN u.name ELSE t.name || ' of ' || u.name END AS decided_by, h.reason
    FROM fcon.hold h
    LEFT JOIN fcon.api_token t ON t.tenant_id = %(tenant_id)s AND h.decided_by = 'token:' || t.id::text
    LEFT JOIN fcon.user u ON u.tenant_id = %(tenant_id)s
        AND (u.id = t.user_id OR h.decided_by = 'user:' || u.id::text)
    LEFT JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = h.route_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = h.delivery_id
    LEFT JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = d.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE h.tenant_id = %(tenant_id)s
    ORDER BY h.state <> 'waiting', h.created_at, h.id
"""


def list_holds(store: Store, caller: Caller) -> list[HoldShown]:
    """The tenant's holds, waiting ones first, oldest first; for an approver (`require_hold_approver`)."""
    require_hold_approver(store, caller)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_all(_Listed, _LIST)
        schemes = {row.dataset_id: dataset_of(tx, row.dataset_id).scheme for row in found}
    return [
        HoldShown(
            row.id,
            row.kind,
            row.route,
            None if row.values is None else business_name(schemes[row.dataset_id], row.values, row.labels),
            row.version,
            row.state,
            row.decided_by,
            row.reason,
        )
        for row in found
    ]
