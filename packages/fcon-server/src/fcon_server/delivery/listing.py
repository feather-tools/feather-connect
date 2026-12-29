"""What the ledger shows of a route, for `fcon data deliveries`, `follow`, `xref`, `set-aside` and `waiting`.

Each reads inside the caller's transaction and gives plain rows the command words or prints as
JSON (the command contract of issue 36). A route is named in full, as the catalog names it. A
slice is shown by its business name (`fcon_sdk.core.partitions`); a version by its number in its
slice. What a waiting delivery waits behind is computed here, never stored (adversarial review):
the version of the first earlier delivery of its slice not done for ordering, or one applying. A
record is followed to its latest answered delivery on the route; what was received and sent is
shown only to a caller allowed personal data. A delivery shows what its route's transforms looked
up: each dataset's version and commit, pinned at its first lookup (route-transforms, decision 4).
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from fcon_sdk.core.partitions import business_name
from fcon_server.data import lookups
from fcon_server.data.blocks import decode_records
from fcon_server.data.lookups import LookedUp
from fcon_server.data.snapshot import SnapshotError, content_as_of
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger, order
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Route:
    """A route named in full: its id and its dataset's."""

    id: UUID
    dataset_id: UUID


_ROUTE = """
    SELECT e.id, ds.id AS dataset_id FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    JOIN fcon.catalog_entry ds
        ON ds.tenant_id = %(tenant_id)s AND ds.kind = 'dataset' AND ds.name = d.definition ->> 'dataset'
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.name = %(name)s
"""


def _route(tx: Transaction, name: str) -> _Route:
    """The route named `name`; raises `LookupError` when the catalog has none."""
    found = tx.fetch_one(_Route, _ROUTE, {"name": name})
    if found is None:
        raise LookupError(f"no route named {name}")
    return found


def route_id(tx: Transaction, name: str) -> UUID:
    """The id of the route named `name` in full; raises `LookupError` when the catalog has none."""
    return _route(tx, name).id


@dataclass(frozen=True)
class _Name:
    """An entry's name."""

    name: str


def route_name(tx: Transaction, route_id: UUID) -> str:
    """The route's name in full; raises `LookupError` for an id the catalog has no route of."""
    found = tx.fetch_one(
        _Name,
        "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND kind = 'route'",
        {"id": route_id},
    )
    if found is None:
        raise LookupError(f"no route {route_id}")
    return found.name


@dataclass(frozen=True)
class Counts:
    """A delivery's counts of changes, as `block_done` added them up; of those that wait or are set aside, how many are now (`OPEN_NOW`)."""

    applied: int = 0
    already_current: int = 0
    refused: int = 0
    set_aside: int = 0
    waiting_approval: int = 0
    waiting_parent: int = 0
    waiting_earlier: int = 0
    replaced: int = 0


@dataclass(frozen=True)
class AttemptShown:
    """One attempt of a delivery: its number, its state, and its error's kind and cleaned message."""

    number: int
    state: str
    error_kind: str | None
    error_message: str | None


@dataclass(frozen=True)
class DeliveryShown:
    """One delivery as `fcon data deliveries` shows it.

    `version` and `waits_behind` and `superseded_by` are version numbers in the slice, or None;
    `waits_behind_slice` names the slice of the delivery it waits behind when that is another, as
    where a route's slices apply one at a time (#207, ADR 0061);
    `records` is how many records a state delivery sends, None for another or one that cannot be read;
    `matched_by_rule` is how many of its changes each rule matched, held or only watched, by its name.
    """

    id: UUID
    slice: str
    version: int | None
    commit_number: int
    kind: str
    content: str
    state: str
    reason: str | None
    waits_behind: int | None
    superseded_by: int | None
    replay_of: UUID | None
    records: int | None
    counts: Counts
    matched_by_rule: dict[str, int]
    waits_behind_slice: str | None = None
    attempts: list[AttemptShown] = field(default_factory=list[AttemptShown])
    lookups: list[LookedUp] = field(default_factory=list[LookedUp])  # its transforms' lookup pins


@dataclass(frozen=True)
class StartShown:
    """A route's starting point: the commit it started from, why, and when."""

    as_of_commit: int
    reason: str
    at: datetime


@dataclass(frozen=True)
class RouteDeliveries:
    """A route's starting points and its deliveries, by slice, then commit, then when made."""

    route: str
    starts: list[StartShown]
    deliveries: list[DeliveryShown]


@dataclass(frozen=True)
class _DeliveryRow:
    """A delivery of the route as the query reads it, with its slice and version number."""

    id: UUID
    partition_id: UUID
    values: dict[str, Any]
    labels: dict[str, str]
    version: int | None
    commit_number: int
    kind: str
    content: str
    state: str
    reason: str | None
    replay_of_id: UUID | None
    superseded_by_id: UUID | None
    applied: int
    already_current: int
    refused: int
    set_aside: int
    waiting_for_approval: int
    waiting_for_parent: int
    waiting_for_earlier: int
    replaced: int
    matched_by_rule: dict[str, int]


# What of a delivery's records is set aside now, or waits, and for what: its own counts say how many ever were.
# All that a delivery held whole keeps to be decided waits for approval, though none was taken out.
OPEN_NOW: LiteralString = """
    (SELECT count(*) FROM fcon.set_aside_record s WHERE s.tenant_id = %(tenant_id)s AND s.delivery_id = d.id
        AND s.state = 'open') AS set_aside,
    (SELECT count(*) FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.delivery_id = d.id
        AND w.state = 'waiting' AND w.waits_for = 'approval')
    + CASE WHEN d.state <> 'held' THEN 0 ELSE (
        SELECT coalesce(sum(k.new_count + k.update_count + k.delete_count), 0)::bigint FROM fcon.kept_change_block k
        WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = d.id AND NOT EXISTS (
            SELECT FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.kept_block_id = k.id)
    ) END AS waiting_for_approval,
    (SELECT count(*) FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.delivery_id = d.id
        AND w.state = 'waiting' AND w.waits_for = 'parent') AS waiting_for_parent,
    (SELECT count(*) FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.delivery_id = d.id
        AND w.state = 'waiting' AND w.waits_for = 'earlier') AS waiting_for_earlier
"""
_DELIVERIES_READ: LiteralString = """
    SELECT d.id, d.partition_id, p."values", p.labels, v.number AS version, d.commit_number, d.kind, d.content,
        d.state, CASE WHEN d.state = 'held' THEN coalesce(d.verdict ->> 'why', d.reason) ELSE d.reason END AS reason,
        d.replay_of_id, d.superseded_by_id, d.applied, d.already_current, d.refused, d.replaced,
        d.matched_by_rule,
"""
_DELIVERIES_OF: LiteralString = """
    FROM fcon.delivery d
    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = d.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
    ORDER BY p.starts_at NULLS FIRST, p.values_key, d.commit_number, d.id
"""
_DELIVERIES = _DELIVERIES_READ + OPEN_NOW + _DELIVERIES_OF


@dataclass(frozen=True)
class _AttemptRow:
    """An attempt of one of the route's deliveries."""

    delivery_id: UUID
    number: int
    state: str
    error_kind: str | None
    error_message: str | None


_ATTEMPTS = """
    SELECT a.delivery_id, a.number, a.state, a.error_kind, a.error_message FROM fcon.delivery_attempt a
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = a.delivery_id
    WHERE a.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s ORDER BY a.number
"""
_STARTS = """
    SELECT as_of_commit, reason, created_at AS at FROM fcon.route_start
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id
"""


def deliveries(tx: Transaction, name: str) -> RouteDeliveries:
    """The route's starting points and deliveries; raises `LookupError` for a route the catalog has none of.

    A held delivery says why it waits, as it was judged, whatever the route's approval is now
    (approval-gate, decision 9); one held by a version before the gate keeps the reason it had.
    """
    route = _route(tx, name)
    dataset = dataset_of(tx, route.dataset_id)
    rows = tx.fetch_all(_DeliveryRow, _DELIVERIES, {"route_id": route.id})
    attempts: dict[UUID, list[AttemptShown]] = {}
    for attempt in tx.fetch_all(_AttemptRow, _ATTEMPTS, {"route_id": route.id}):
        shown = AttemptShown(attempt.number, attempt.state, attempt.error_kind, attempt.error_message)
        attempts.setdefault(attempt.delivery_id, []).append(shown)
    versions = {row.id: row.version for row in rows}
    pins = lookups.looked_up(tx, "delivery_id", [row.id for row in rows])
    behind = {row.id: _waits_behind(tx, dataset, row, rows) for row in rows}
    shown = [
        DeliveryShown(
            id=row.id,
            slice=_slice(dataset, row),
            version=row.version,
            commit_number=row.commit_number,
            kind=row.kind,
            content=row.content,
            state=row.state,
            reason=row.reason,
            waits_behind=behind[row.id][0],
            waits_behind_slice=behind[row.id][1],
            superseded_by=None if row.superseded_by_id is None else versions.get(row.superseded_by_id),
            replay_of=row.replay_of_id,
            records=_records(tx, dataset, row),
            counts=Counts(
                row.applied,
                row.already_current,
                row.refused,
                row.set_aside,
                row.waiting_for_approval,
                row.waiting_for_parent,
                row.waiting_for_earlier,
                row.replaced,
            ),
            matched_by_rule=row.matched_by_rule,
            attempts=attempts.get(row.id, []),
            lookups=pins.get(row.id, []),
        )
        for row in rows
    ]
    return RouteDeliveries(name, tx.fetch_all(StartShown, _STARTS, {"route_id": route.id}), shown)


def _waits_behind(
    tx: Transaction, dataset: Dataset, row: _DeliveryRow, rows: list[_DeliveryRow]
) -> tuple[int | None, str | None]:
    """The version a waiting delivery waits behind, and that delivery's slice when it is another; else (None, None).

    As the sender judges it (`order.waits_behind`): where slices apply one at a time, it may be another slice's.
    """
    if row.state != "waiting":
        return None, None
    blocker = order.waits_behind(tx, ledger.read(tx, row.id))
    found = next((other for other in rows if blocker is not None and other.id == blocker.delivery_id), None)
    if found is None:
        return None, None
    return found.version, None if found.partition_id == row.partition_id else _slice(dataset, found)


def _slice(dataset: Dataset, row: _DeliveryRow) -> str:
    """The delivery's slice, by the words the business knows it by."""
    return business_name(dataset.scheme, row.values, row.labels)


def _records(tx: Transaction, dataset: Dataset, row: _DeliveryRow) -> int | None:
    """How many records a state delivery sends: its slice's as of its commit; None for another, or one unread."""
    if row.content != "state":
        return None
    try:
        return len(content_as_of(tx, dataset, row.partition_id, row.commit_number))
    except SnapshotError:
        return None


@dataclass(frozen=True)
class SentAnswer:
    """What the destination answered for a change: its outcome, its id of the record, and why."""

    outcome: str
    dest_id: str | None
    reason: str | None


@dataclass(frozen=True)
class Followed:
    """A record followed on a route to its latest answered delivery: received, sent, answered, and which delivery.

    `received` and `sent` are None for a caller not allowed personal data; all is None for a
    record never answered on the route.
    """

    key: str
    received: dict[str, Any] | None
    sent: Any
    answer: SentAnswer | None
    delivery_id: UUID | None


@dataclass(frozen=True)
class _AnswerBlock:
    """One block of answers of the route, with its delivery's slice and commit."""

    delivery_id: UUID
    partition_id: UUID
    commit_number: int
    data: bytes


# Newest first: a later commit, then a later attempt's answers.
_ANSWERS = """
    SELECT a.delivery_id, d.partition_id, d.commit_number, a.data FROM fcon.delivery_answer a
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = a.delivery_id
    WHERE a.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
    ORDER BY a.created_at DESC, d.commit_number DESC, d.id DESC, a.block_number DESC
"""


def follow(tx: Transaction, name: str, key: str, *, may_see_personal_data: bool) -> Followed:
    """The record of `key` on the route, followed to the delivery that answered for it last.

    Last means last sent, not highest commit: a resent record keeps its older commit. It reads the
    route's answer blocks newest first until one holds the key: fine for a developer's command. The
    record as received is None when its slice can no longer be read at that commit. Raises
    `LookupError` for a route the catalog has none of.
    """
    route = _route(tx, name)
    for block in tx.fetch_all(_AnswerBlock, _ANSWERS, {"route_id": route.id}):
        answers = [record.fields for record in decode_records(block.data) if record.fields["key"] == key]
        if not answers:
            continue
        answer = answers[-1]
        shown = SentAnswer(str(answer["outcome"]), answer["dest_id"], answer["reason"])
        if not may_see_personal_data:
            return Followed(key, None, None, shown, block.delivery_id)
        dataset = dataset_of(tx, route.dataset_id)
        try:
            received = content_as_of(tx, dataset, block.partition_id, block.commit_number).get(key)
        except SnapshotError:
            received = None
        return Followed(key, received, json.loads(str(answer["payload"])), shown, block.delivery_id)
    return Followed(key, None, None, None, None)


@dataclass(frozen=True)
class CrossReferenceShown:
    """A piece of a key on the route: its `change_id`, the destination's id, and the delivery that set it."""

    key: str
    change_id: str
    dest_id: str | None
    delivery_id: UUID


_CROSS_REFERENCES = """
    SELECT key, change_id, destination_id AS dest_id, delivery_id FROM fcon.cross_reference
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = %(key)s ORDER BY change_id
"""


def cross_references(tx: Transaction, name: str, key: str) -> list[CrossReferenceShown]:
    """The key's cross-references on the route, a row per piece; raises `LookupError` for an unknown route."""
    route = _route(tx, name)
    return tx.fetch_all(CrossReferenceShown, _CROSS_REFERENCES, {"route_id": route.id, "key": key})


@dataclass(frozen=True)
class SetAsideShown:
    """A record set aside: its id, its key, why (kind and text) and its state."""

    id: UUID
    key: str
    reason_kind: str
    reason: str
    state: str


# The route's own, and those set aside at read, for every route of the dataset.
_SET_ASIDE = """
    SELECT id, key, reason_kind, reason, state FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s
        AND (route_id = %(route_id)s OR (route_id IS NULL AND dataset_id = %(dataset_id)s))
    ORDER BY created_at, id
"""


def set_aside(tx: Transaction, name: str) -> list[SetAsideShown]:
    """The records set aside on the route, or at read for its dataset; raises `LookupError` for an unknown route."""
    route = _route(tx, name)
    return tx.fetch_all(SetAsideShown, _SET_ASIDE, {"route_id": route.id, "dataset_id": route.dataset_id})


@dataclass(frozen=True)
class WaitingShown:
    """A record taken out of its delivery: its id, key, what it waits for, its parent's key and its state."""

    id: UUID
    key: str
    waits_for: str
    parent_key: str | None
    state: str


_WAITING = """
    SELECT id, key, waits_for, parent_key, state FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY created_at, id
"""


def waiting(tx: Transaction, name: str) -> list[WaitingShown]:
    """The records of the route waiting for approval or a parent; raises `LookupError` for an unknown route."""
    route = _route(tx, name)
    return tx.fetch_all(WaitingShown, _WAITING, {"route_id": route.id})
