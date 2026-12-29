"""One record followed by its key: as it is now, version by version backwards, and on each route (R7.16, R7.6).

Record state says which slice the record is in and which version changed it last. The history looks
back from there through the slice's versions, `LOOKED_THROUGH` a page (dashboard-pages, design
decision 4), and goes on in the slice a record came from where a version says it moved. It stops
where versions are no longer kept, or before one of more than `BLOCKS_READ` blocks, which it counts
before it reads any. Only the key column of a block is read until one holds the key.

Personal values are hidden (`masking`). What a route's transforms sent the record as may hold one
too, so the key sent, and a destination's id that is it, or can't be told from it, are only for a
caller who may see personal data. The destination's own reason for a refusal is an operator's, as
the delivery is: it is the destination's own text (decision 1).
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fcon_server.data.blocks import decode_column, decode_records
from fcon_server.data.browsing import DatasetHead, the_dataset
from fcon_server.data.masking import HIDDEN, Personal, destination_id, personal_of
from fcon_server.data.versions import Dataset, partitions
from fcon_server.delivery.retrying import Retrying
from fcon_server.delivery.routes import route, routes_of
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import RIGHTS, Action, Caller, require

type Change = Literal["added", "changed", "deleted"]

LOOKED_THROUGH = 50  # versions a page of the history looks through
BLOCKS_READ = 400  # blocks at most, however large those versions are


@dataclass(frozen=True)
class Place:
    """Where a page of the history starts: in this slice, before this commit."""

    slice_id: UUID
    before: int

    def text(self) -> str:
        """The place as it goes in an address."""
        return f"{self.before}~{self.slice_id}"


_LONGEST_NUMBER = 18


def place_of(text: str) -> Place | None:
    """The place `Place.text` wrote; None for one that does not read back."""
    before, _, slice_id = text.partition("~")
    if not (before.isascii() and before.isdigit() and len(before) <= _LONGEST_NUMBER):
        return None
    try:
        return Place(UUID(slice_id), int(before))
    except ValueError:
        return None


@dataclass(frozen=True)
class RecordVersion:
    """A version that changed the record: in which slice, what it did, and the names of the fields that differ.

    `differs` is None where what was there before is further back than the page looked. `moved_from`
    names the slice the record was in until then.
    """

    number: int
    slice_id: UUID
    slice_name: str
    read_at: datetime
    change: Change
    differs: tuple[str, ...] | None = None
    moved_from: str | None = None


@dataclass(frozen=True)
class OnRoute:
    """What came of the record on a route: in words, when, the destination's id of it, and, for an operator, more.

    `sent_as` is the key the destination got, None when its delivery's answers no longer say, and `HIDDEN` for
    one who may not see personal data, as `dest_id` is when it may be that key. `reason` and `delivery_id` are None for a caller who may not see deliveries, as when there is none;
    so is `retrying`, how far a delivery of it being tried again has got.
    """

    route: str
    outcome: str
    at: datetime | None = None
    dest_id: str | None = None
    delivery_id: UUID | None = None
    sent_as: str | None = None
    reason: str | None = None
    retrying: Retrying | None = None


@dataclass(frozen=True)
class History:
    """A record: where it is now, its fields as they may be shown, what came of it on each route, and a page of its versions.

    `ended` says why the history stops before the record's first version, when it does, and `no_fields`
    why no field is shown when it is not that they are no longer kept.
    """

    dataset: DatasetHead
    key: str
    slice_id: UUID
    slice_name: str
    is_present: bool
    last_changed_by: int
    fields: dict[str, str]
    routes: tuple[OnRoute, ...]
    versions: tuple[RecordVersion, ...]
    further: Place | None
    ended: str | None = None
    no_fields: str | None = None


@dataclass(frozen=True)
class _State:
    """A record's state, with the version that last changed it."""

    partition_id: UUID
    is_present: bool
    number: int
    commit_number: int


_STATE = """
    SELECT s.partition_id, s.is_present, v.number, v.commit_number FROM fcon.record_state s
    JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.changed_version_id
    WHERE s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s AND s.key = %(key)s
"""


@dataclass(frozen=True)
class _Version:
    """A version of a slice, as the history looks through it."""

    id: UUID
    number: int
    commit_number: int
    state: str
    read_at: datetime
    block_count: int  # of its records; its list of keys is not looked through


_VERSIONS = """
    SELECT id, number, commit_number, state, coalesce(sealed_at, created_at) AS read_at,
        (SELECT count(*) FROM fcon.record_block b
            WHERE b.tenant_id = %(tenant_id)s AND b.version_id = version.id AND b.kind = 'records') AS block_count
    FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(slice_id)s AND number IS NOT NULL
        AND commit_number < %(before)s
    ORDER BY number DESC LIMIT %(limit)s
"""


@dataclass(frozen=True)
class _Block:
    """A records block of a version, without its bytes."""

    id: UUID
    left_out_rows: list[int]
    added_rows: list[int]


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_BLOCKS = """
    SELECT id, left_out_rows, added_rows FROM fcon.record_block
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND kind = 'records' ORDER BY number DESC
"""
_BLOCK = "SELECT data FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Held:
    """What a version holds of the record."""

    change: Change
    fields: dict[str, Any]
    moved_from: UUID | None


@dataclass(frozen=True)
class _Found:
    """A version that changed the record, with what it holds of it."""

    version: _Version
    slice_id: UUID
    held: _Held


class _Looking:
    """Looks back through the versions for one key, counting what it has read."""

    def __init__(self, tx: Transaction, dataset: Dataset, key: str) -> None:
        self._tx = tx
        self._dataset = dataset
        self._key = key
        self._versions = 0
        self._blocks = 0
        self._held: dict[UUID, _Held | None] = {}  # what each version read so far holds of the record
        self.found: list[_Found] = []
        self.further: Place | None = None
        self.ended: str | None = None

    def back_from(self, place: Place) -> None:
        """Looks back from the place until the versions, or what a page may read, run out."""
        at: Place | None = place
        while at is not None:
            at = self._through_slice(at)

    def _through_slice(self, at: Place) -> Place | None:
        """Looks through one slice from the place; gives where the record was before it came to it, if a version says."""
        params = {"slice_id": at.slice_id, "before": at.before, "limit": LOOKED_THROUGH + 1}
        for version in self._tx.fetch_all(_Version, _VERSIONS, params):
            if self._versions >= LOOKED_THROUGH or (self._versions and not self._can_read(version)):
                self.further = Place(at.slice_id, version.commit_number + 1)
                return None
            if version.state != "sealed":
                self.ended = f"The records of version {version.number} and those before it are no longer kept."
                return None
            if not self._can_read(version):
                self.ended = f"{_too_large(version)}: what it and those before it did is not shown."
                return None
            self._versions += 1
            held = self.held_by(version)
            if held is None:
                continue
            self.found.append(_Found(version, at.slice_id, held))
            if held.moved_from is not None:
                return Place(held.moved_from, version.commit_number)
        return None

    def _can_read(self, version: _Version) -> bool:
        """Whether the version's blocks are no more than the page may still read."""
        return self._blocks + version.block_count <= BLOCKS_READ

    def held_by(self, version: _Version) -> _Held | None:
        """What the version holds of the record; None when it left it alone. A version is read once."""
        if version.id not in self._held:
            self._held[version.id] = self._read(version.id)
        return self._held[version.id]

    def _read(self, version_id: UUID) -> _Held | None:
        """The version's last row of the key that is a change; None for none."""
        for block in self._tx.fetch_all(_Block, _BLOCKS, {"version_id": version_id}):
            self._blocks += 1
            stored = self._tx.fetch_one(_Data, _BLOCK, {"id": block.id})
            if stored is None:  # pragma: no cover - retention took the block in the moment since it was listed
                continue
            keys = decode_column(stored.data, self._dataset.key_field)
            left_out = set(block.left_out_rows)
            rows = [row for row, value in enumerate(keys) if str(value) == self._key and row not in left_out]
            if rows:
                record = decode_records(stored.data)[rows[-1]]
                change: Change = (
                    "deleted" if record.is_deleted else "added" if rows[-1] in block.added_rows else "changed"
                )
                return _Held(change, record.fields, record.moved_from)
        return None


def _too_large(version: _Version) -> str:
    """Why a version is not looked through."""
    return f"Version {version.number} holds more than {BLOCKS_READ} blocks of records, too many to look through here"


def _differing(newer: _Held, older: _Held | None) -> tuple[str, ...] | None:
    """The names of the fields a change made differ from the version before; None when that one was not looked at."""
    if newer.change != "changed":
        return ()
    if older is None:
        return None
    names = {*newer.fields, *older.fields}
    return tuple(sorted(name for name in names if newer.fields.get(name) != older.fields.get(name)))


def _versions(
    tx: Transaction, dataset: Dataset, personal: Personal, found: Sequence[_Found]
) -> tuple[RecordVersion, ...]:
    """The versions found, each with its slice by name and what it changed."""
    ids = {each.slice_id for each in found} | {each.held.moved_from for each in found if each.held.moved_from}
    names = {
        each.id: personal.slice_name(dataset.scheme, each.values, each.labels) for each in partitions(tx, list(ids))
    }
    before = [each.held for each in found[1:]]
    return tuple(
        RecordVersion(
            each.version.number,
            each.slice_id,
            names[each.slice_id],
            each.version.read_at,
            each.held.change,
            _differing(each.held, older),
            None if each.held.moved_from is None else names.get(each.held.moved_from),
        )
        for each, older in zip(found, [*before, None], strict=False)
    )


# -- on the routes ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Event:
    """The last thing that happened to the record on a route: which, its state, and the delivery it was in."""

    what: str
    state: str
    waits_for: str | None
    reason: str | None
    dest_id: str | None
    is_deleted: bool
    delivery_id: UUID | None
    at: datetime


# What the destination took, what was set aside, what waits, what was let go and is on its way or stopped: the newest
# of them is how it stands. One let go that the destination took is among the taken.
_LAST = """
    SELECT * FROM (
        SELECT 'taken' AS what, d.state, NULL AS waits_for, NULL AS reason, x.destination_id AS dest_id, x.is_deleted,
            x.delivery_id, x.updated_at AS at
        FROM fcon.cross_reference x JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = x.delivery_id
        WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.key = %(key)s
        UNION ALL
        SELECT 'set aside', state, NULL, reason, NULL, false, delivery_id, updated_at FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = %(key)s
            AND state IN ('open', 'retrying', 'dismissed')
        UNION ALL
        SELECT 'waiting', state, waits_for, NULL, NULL, false, delivery_id, updated_at FROM fcon.waiting_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = %(key)s AND state = 'waiting'
        UNION ALL
        SELECT 'released', d.state, NULL, d.reason, NULL, false, d.id, greatest(w.updated_at, d.updated_at)
        FROM fcon.waiting_record w
        JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = w.released_delivery_id
        WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.key = %(key)s AND w.state = 'released'
            AND d.state <> 'applied' AND NOT EXISTS (
                SELECT FROM fcon.cross_reference x
                WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.key = %(key)s
                    AND x.delivery_id = d.id)
    ) each ORDER BY at DESC, what LIMIT 1
"""
_SET_ASIDE = {
    "open": "refused; set aside, waiting for an operator",
    "retrying": "refused; being sent again",
    "dismissed": "refused; dismissed by an operator",
}
_WAITS_FOR = {
    "approval": "waits for approval",
    "parent": "waits for its parent record",
    "earlier": "waits behind an earlier change",
}


def _outcome(last: _Event) -> str:
    """How the record stands on the route, in words."""
    if last.what == "set aside":
        return _SET_ASIDE[last.state]
    if last.what == "waiting":
        return _WAITS_FOR.get(last.waits_for or "", "waiting")
    if last.what == "released":
        return _OF_DELIVERY[last.state]
    if last.state in ("reversing", "reversed"):
        return last.state
    return "deleted" if last.is_deleted else "applied"


@dataclass(frozen=True)
class _AnswerBlock:
    """A block of a delivery's answers, without its bytes."""

    id: UUID


_ANSWERS = """
    SELECT id FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s ORDER BY block_number DESC LIMIT %(limit)s
"""
_ANSWER = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_ANSWER_BLOCKS = 40  # of one delivery, looked through for what the record was sent as


def _sent_as(tx: Transaction, delivery_id: UUID, key: str) -> str | None:
    """The key the destination was sent for the record, from the delivery's answers; None when not found among them."""
    for block in tx.fetch_all(_AnswerBlock, _ANSWERS, {"delivery_id": delivery_id, "limit": _ANSWER_BLOCKS}):
        data = b"".join(each.data for each in tx.fetch_all(_Data, _ANSWER, {"id": block.id}))
        keys = decode_column(data, "key")
        if key in keys:
            sent = decode_column(data, "sent_key")[keys.index(key)]
            return None if sent is None else str(sent)
    return None


@dataclass(frozen=True)
class _Newest:
    """The newest delivery on a route that carries the record's last change, and whether an approver rejected it whole.

    `last_error` is its last attempt's error; `is_retrying` whether that error left it to be tried again.
    """

    id: UUID
    state: str
    reason: str | None
    at: datetime
    is_rejected: bool
    last_error: str | None
    is_retrying: bool
    tries_spent: int
    next_try_at: datetime | None


# Of the version that last changed the record; or of the slice's state since then, which names no version.
_NEWEST = """
    SELECT d.id, d.state, d.reason, d.updated_at AS at, EXISTS (
            SELECT FROM fcon.hold h WHERE h.tenant_id = %(tenant_id)s AND h.delivery_id = d.id
                AND h.kind = 'delivery' AND h.state = 'rejected') AS is_rejected,
        last.error_message AS last_error,
        coalesce(d.state IN ('waiting', 'applying') AND last.state = 'retried', false) AS is_retrying,
        (SELECT count(*) FROM fcon.delivery_attempt c WHERE c.tenant_id = %(tenant_id)s AND c.delivery_id = d.id
            AND c.is_chargeable AND c.number >= d.tries_from_attempt) AS tries_spent,
        (SELECT min(k.not_before) FROM fcon.task k WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = d.id
            AND k.state IN ('queued', 'waiting')) AS next_try_at
    FROM fcon.delivery d
    LEFT JOIN LATERAL (
        SELECT t.state, t.error_message FROM fcon.delivery_attempt t
        WHERE t.tenant_id = %(tenant_id)s AND t.delivery_id = d.id ORDER BY t.number DESC LIMIT 1
    ) last ON true
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(slice_id)s
        AND d.commit_number >= %(commit)s
        AND (v.commit_number = %(commit)s OR d.content = 'state')
    ORDER BY d.commit_number DESC, d.id DESC LIMIT 1
"""
NOT_SENT = "not sent yet"
BEING_TRIED_AGAIN = "retrying"
_OF_DELIVERY = {
    "waiting": "waits to be sent",
    "applying": "being sent",
    "applied": "applied",
    "failed": "failed; its delivery waits for an operator",
    "held": "waits for approval; with its whole delivery",
    "skipped": "not sent; its delivery was skipped",
    "superseded": "not sent; a newer delivery takes its place",
    "lost": "not sent; its version was lost",
    "reversing": "reversing",
    "reversed": "reversed",
}


@dataclass(frozen=True)
class _Sent:
    """The record asked for on the routes: its key and its state, and what the caller may see of it there."""

    key: str
    state: _State
    may_see_personal_data: bool
    may_see_deliveries: bool


def _on_routes(tx: Transaction, dataset: Dataset, sent: _Sent) -> tuple[OnRoute, ...]:
    """What came of the record on each route of its dataset, by the route's name."""
    routes = sorted(routes_of(tx, dataset.id), key=lambda each: each.name)
    return tuple(_on_route(tx, route.id, route.name, sent) for route in routes)


def _on_route(tx: Transaction, route_id: UUID, name: str, sent: _Sent) -> OnRoute:
    """What came of the record on the route: the last thing that happened to it there, or to the delivery of its last change."""
    last = tx.fetch_one(_Event, _LAST, {"route_id": route_id, "key": sent.key})
    of = {"route_id": route_id, "slice_id": sent.state.partition_id, "commit": sent.state.commit_number}
    newest = tx.fetch_one(_Newest, _NEWEST, of)
    line = OnRoute(name, NOT_SENT)
    if last is not None:
        sent_as = None if last.delivery_id is None else _sent_as(tx, last.delivery_id, sent.key)
        line = OnRoute(name, _outcome(last), last.at, last.dest_id, last.delivery_id, sent_as, last.reason)
    if newest is not None and _tells_more(newest, last):
        line = replace(line, outcome=_of_newest(newest), at=newest.at, delivery_id=newest.id, reason=_why(newest))
        if newest.is_retrying:
            most = int(route(tx, route_id).setting("tries"))
            line = replace(line, retrying=Retrying(newest.tries_spent, most, newest.last_error, newest.next_try_at))
    return _as_may_be_seen(line, sent)


def _of_newest(newest: _Newest) -> str:
    """How the record stands by the delivery of its last change, in words."""
    if newest.is_rejected:
        return "rejected; with its whole delivery"
    return BEING_TRIED_AGAIN if newest.is_retrying else _OF_DELIVERY[newest.state]


def _why(newest: _Newest) -> str | None:
    """Why the delivery of the record's last change stands as it does: the error a failed or retried try ended with, else its reason.

    The error first, since a catch-up or a replay keeps why it was made as its reason.
    """
    if newest.state == "failed" or newest.is_retrying:
        return newest.last_error or newest.reason
    return newest.reason


def _tells_more(newest: _Newest, last: _Event | None) -> bool:
    """Whether the delivery of the record's last change says how it stands, rather than what last happened to the record.

    One still to be tried says nothing of a record never sent, unless a try of it already failed and waits to be tried again.
    """
    if last is None:
        return newest.state != "waiting" or newest.is_retrying
    return newest.state != "applied" and newest.id != last.delivery_id and newest.at >= last.at


def _as_may_be_seen(line: OnRoute, sent: _Sent) -> OnRoute:
    """The line without what the caller may not see."""
    if not sent.may_see_deliveries:
        line = replace(line, delivery_id=None, reason=None, retrying=None)
    if sent.may_see_personal_data:
        return line
    return replace(
        line,
        sent_as=None if line.sent_as is None else HIDDEN,
        dest_id=destination_id(line.dest_id, sent.key, line.sent_as),
    )


class NoSuchRecordError(LookupError):
    """The dataset never had a record of this key; `dataset` is its page's head."""

    def __init__(self, dataset: DatasetHead, key: str) -> None:
        super().__init__(f"{dataset.name} has no record {key}")
        self.dataset = dataset
        self.key = key


def follow_record(store: Store, caller: Caller, name: str, key: str, start: Place | None = None) -> History:
    """The dataset's record of this key and a page of its history, from `start` back; for anyone who may see stored data.

    Raises `NotFoundError` for a dataset the caller's tenant has not, or a start in a slice not the
    dataset's, and `NoSuchRecordError` for a key it never had.
    """
    require(store, caller, Action.SEE_STORED_DATA)
    may_see_deliveries = caller.role.rank >= RIGHTS[Action.SEE_DELIVERIES].rank
    with store.transaction(caller.context) as tx:
        dataset, head = the_dataset(tx, name)
        asked = {"dataset_id": dataset.id, "key": key}
        state = None if "\0" in key else tx.fetch_one(_State, _STATE, asked)  # no text of the database has one
        if state is None:
            raise NoSuchRecordError(head, key)
        newest = Place(state.partition_id, state.commit_number + 1)
        slices = {each.id: each for each in partitions(tx, [state.partition_id, (start or newest).slice_id])}
        if any(each.dataset_id != dataset.id for each in slices.values()) or (start or newest).slice_id not in slices:
            raise NotFoundError
        looking = _Looking(tx, dataset, key)
        looking.back_from(start or newest)
        now, no_fields = _content_now(tx, looking, newest)
        personal = personal_of(tx, dataset.id, dataset.key_field)
        routes = _on_routes(tx, dataset, _Sent(key, state, caller.may_see_personal_data, may_see_deliveries))
        versions = _versions(tx, dataset, personal, looking.found)
    current = slices[state.partition_id]
    return History(
        dataset=head,
        key=key,
        slice_id=current.id,
        slice_name=personal.slice_name(dataset.scheme, current.values, current.labels),
        is_present=state.is_present,
        last_changed_by=state.number,
        fields=personal.shown(now),
        routes=routes,
        versions=versions,
        further=looking.further,
        ended=looking.ended,
        no_fields=no_fields,
    )


def _content_now(tx: Transaction, looking: _Looking, newest: Place) -> tuple[dict[str, Any], str | None]:
    """The record's fields as the version that last changed it holds them; or none, and why when it is not too old for that."""
    version = tx.fetch_one(_Version, _VERSIONS, {"slice_id": newest.slice_id, "before": newest.before, "limit": 1})
    if version is None or version.state != "sealed":
        return {}, None
    if version.block_count > BLOCKS_READ:
        return {}, f"{_too_large(version)}."
    held = looking.held_by(version)
    return ({} if held is None else held.fields), None
