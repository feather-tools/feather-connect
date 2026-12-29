"""What a sender asks the ledger while it sends a delivery (design decisions 1 and 4; adversarial review 1 to 3).

Every service takes the caller's transaction and the attempt `start` gave, and first checks the
attempt is still the delivery's running one with a live lease on the database's clock; else
`LeaseLostError`, and the sender stops. `renew` moves the lease on; `mark_block_started` records
the block being sent, committed before the destination is called, so a later attempt knows it is
maybe sent (`fcon_sdk.core.sending`). `blocks_to_send` gives the blocks no `delivery_block` row
marks done. `block_changes` gives a block's changes:

- `changes`: the version's records blocks, one to one, without the rows sealing left out; a
  deleted record is a delete of its key, carrying the key's last stored content (the slice as of
  the commit before), for the route's transforms in the host (route-transforms decision 2).
- `state`: the slice's present records as of the delivery's commit (the snapshot, pinned since
  the delivery was made), in key order, in blocks of the size fixed at the first attempt.
- `records`: the records released into the delivery, each read from its version's block and row;
  a forced delivery's are its keys' current copies, read as it is sent (`forcing`), one block per
  `batch-size` of its keys, a record gone meanwhile left out of its block.
- `kept`: the changes an approver let go, each as it was kept (`kept`), in the order they would have
  gone without waiting; they are sent as they are, never through the transforms again.

A whole delivery an approver let go keeps its content, and sends what was kept of it the same way.

A delivery being reversed sends instead the pieces the ledger recorded the destination took,
never running the route's transforms again.

A key the route already holds at a higher commit (its cross-reference's `applied_commit`) is
left out and counted replaced, so a late delivery never overwrites newer data; each record is
judged by its own commit, and a state sent to a route replacing whole slices is never cut.
`keep_alive` renews the lease from a timer (`KeptAlive`) while a block is in flight, up to the
route's time limit.
"""

import json
import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg

from fcon_sdk.core.keys import change_id, record_key
from fcon_sdk.core.sending import is_maybe_sent
from fcon_server.data.blocks import BlockRecord, decode_column, decode_records
from fcon_server.data.snapshot import SnapshotError, slice_records_as_of
from fcon_server.delivery import forcing, kept, ledger, verdicts
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import LEASE, Started
from fcon_server.delivery.routes import dataset_of, route
from fcon_server.delivery.slices import state_of
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction

type Operation = Literal["upsert", "delete"]

_log = logging.getLogger("fcon.delivery")


class RecordsGoneError(Exception):
    """A record a delivery carries is in a version no longer kept: the sender fails the delivery as lasting."""


class LeaseLostError(Exception):
    """The attempt is no longer the delivery's running one with a live lease: its sender stops."""

    def __init__(self, attempt: Started) -> None:
        super().__init__(f"attempt {attempt.attempt} of delivery {attempt.delivery_id} no longer holds its lease")


@dataclass(frozen=True)
class RunningAttempt:
    """The attempt's row, checked running with a live lease, locked until the transaction ends."""

    id: UUID
    row_version: int


_RUNNING = """
    SELECT id, row_version FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND number = %(number)s
        AND state = 'running' AND lease_ends_at > statement_timestamp()
    FOR UPDATE
"""


def check_running(tx: Transaction, attempt: Started) -> RunningAttempt:
    """The attempt, still running with a live lease; raises `LeaseLostError` when it is not."""
    found = tx.fetch_one(RunningAttempt, _RUNNING, {"delivery_id": attempt.delivery_id, "number": attempt.attempt})
    if found is None:
        raise LeaseLostError(attempt)
    return found


_SENDING = frozenset({"applying", "reversing"})  # the states a sender works on a delivery in


def running_delivery(tx: Transaction, attempt: Started) -> Delivery:
    """The attempt's delivery, locked, then the attempt checked (the lock order: delivery, then attempt).

    A delivery moved out of applying or reversing under its sender loses the lease as well (round 5).
    Raises `LookupError` when the tenant has no such delivery, `LeaseLostError` as `check_running`.
    """
    delivery = ledger.read(tx, attempt.delivery_id, held=True)
    if delivery.state not in _SENDING:
        raise LeaseLostError(attempt)
    check_running(tx, attempt)
    return delivery


# Only the lease's end and the block being sent move, as the engine's renewal moves a claim's lease:
# progress, not an edit a person makes, so no new row version and no audit record.
_RENEW = """
    UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() + %(lease)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_BLOCK_STARTED = """
    UPDATE fcon.delivery_attempt SET block_started = %(block)s, lease_ends_at = statement_timestamp() + %(lease)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def renew(tx: Transaction, attempt: Started, lease: timedelta = LEASE) -> None:
    """Moves the attempt's lease to end `lease` from the database's now."""
    running_delivery(tx, attempt)
    found = check_running(tx, attempt)
    tx.execute(_RENEW, {"id": found.id, "lease": lease})


def keep_alive(store: Store, context: Context, attempt: Started, block_started_at: datetime) -> bool:
    """Renews the attempt's lease in a transaction of its own, for a timer while a block is in flight.

    Call it on a connection of its own every third of the lease, never inside the transaction that
    records the block. Gives False, renewing nothing, once the block has run longer than the
    route's `time-limit`, or the lease is lost: the sender then stops, and the block counts as
    maybe sent (round 3).
    """
    with store.transaction(context) as tx:
        found = ledger.read(tx, attempt.delivery_id)
        if tx.now() - block_started_at > route(tx, found.route_id).length("time-limit"):
            return False
        try:
            renew(tx, attempt)
        except LeaseLostError:
            return False
    return True


class KeptAlive:
    """While a block is in flight, a timer renews the attempt's lease every `every`, on its own connection (`keep_alive`).

    It stops renewing once `keep_alive` gives False; a renewal the database refuses, busy or out
    of reach, is tried again on the next tick; any other error stops it, logged.
    """

    def __init__(self, store: Store, context: Context, attempt: Started, every: timedelta = LEASE / 3) -> None:
        self._stop = threading.Event()
        self._every_s = every.total_seconds()
        self._started_at = datetime.now(UTC)
        self._thread = threading.Thread(target=self._renew, args=(store, context, attempt), daemon=True)

    def _renew(self, store: Store, context: Context, attempt: Started) -> None:
        """The timer's work: renews every `every` until stopped, or `keep_alive` says to stop.

        Anything else that goes wrong stops it, saying so: the attempt's lease then runs out, and
        its sender finds it lost.
        """
        while not self._stop.wait(self._every_s):
            try:
                if not keep_alive(store, context, attempt, self._started_at):
                    return
            except StoreError, psycopg.OperationalError:  # the database was busy or out of reach: next tick
                continue
            except Exception as err:  # noqa: BLE001  # said, then the lease is left to run out
                _log.warning(
                    "stopped renewing the lease of attempt %d of delivery %s after an unexpected %s",
                    attempt.attempt,
                    attempt.delivery_id,
                    type(err).__name__,
                )
                return

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


def mark_block_started(tx: Transaction, attempt: Started, block: int, lease: timedelta = LEASE) -> None:
    """Records that the attempt starts sending `block`, and renews its lease; commit it before sending."""
    running_delivery(tx, attempt)
    found = check_running(tx, attempt)
    tx.execute(_BLOCK_STARTED, {"id": found.id, "block": block, "lease": lease})


@dataclass(frozen=True)
class BlockToSend:
    """A block not done yet, and whether an earlier attempt may have sent it."""

    number: int
    maybe_sent: bool


@dataclass(frozen=True)
class Origin:
    """Where a released record came from: its version (none for a slice's state) and the delivery it left."""

    version_id: UUID | None
    delivery_id: UUID


@dataclass(frozen=True)
class Change:
    """One change to send: its `change_id` and key, upsert or delete, its fields, and where it is stored.

    `block_number` and `row_index` point to the record: its version's block and row for a
    version's changes or released records, the delivery's block and row for a slice's state.
    `commit_number` is the record's own: its version's, or the state's. A released record also says
    where it came from (`origin`): its version and the delivery it was taken out of, so one refused
    again is set aside pointing there. A piece a reverse sends back is one the ledger recorded:
    its source key, its own `change_id`, and the key and record it was sent with.
    """

    change_id: str
    key: str
    op: Operation
    fields: dict[str, Any]
    block_number: int
    row_index: int
    commit_number: int
    origin: Origin | None = None
    sent_key: str | None = None  # a piece's key as the destination got it, when a route transform changed it


@dataclass(frozen=True)
class Approved:
    """A change an approver let go, as it was kept, and the digest of the group it waited with, if one."""

    change: KeptChange
    group: str | None = None


@dataclass(frozen=True)
class BlockOfChanges:
    """A block's changes to send, and how many were left out because the route holds them newer.

    Where an approver let them go, they are pieces written as they are: `approved` has each as it was
    kept, by its change id, and `undeleted` are the deletes the destination skips, which the ledger records.
    """

    number: int
    changes: list[Change]
    replaced: int
    approved: Mapping[str, Approved] | None = None
    undeleted: tuple[Change, ...] = ()

    @property
    def is_ready(self) -> bool:
        """Whether an approver let its changes go: they are never shaped or judged again."""
        return self.approved is not None


@dataclass(frozen=True)
class _Number:
    """A number a query gives."""

    number: int


_DONE = "SELECT number FROM fcon.delivery_block WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s"
_STARTED_BEFORE = """
    SELECT block_started AS number FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND number < %(number)s
        AND block_started IS NOT NULL
"""


def blocks_to_send(tx: Transaction, attempt: Started) -> list[BlockToSend]:
    """The delivery's blocks no `delivery_block` row marks done, in order, each maybe sent or not.

    A delivery being reversed gets every block: a reverse cut short is sent again whole.
    """
    delivery = running_delivery(tx, attempt)
    params = {"delivery_id": delivery.id, "number": attempt.attempt}
    reversing = delivery.state == "reversing"  # a reverse sends every block again: undoing is safe to repeat
    done: set[int] = set() if reversing else {row.number for row in tx.fetch_all(_Number, _DONE, params)}
    started = {row.number for row in tx.fetch_all(_Number, _STARTED_BEFORE, params)}
    return [
        BlockToSend(number, is_maybe_sent(number in started, previous_outcomes_complete=False))
        for number in range(_block_count(tx, delivery, attempt))
        if number not in done
    ]


def block_changes(tx: Transaction, attempt: Started, block: int) -> BlockOfChanges:
    """The changes of the delivery's block `block`, without those the route holds newer.

    Newer is any piece of the change's record taken at a later commit: before the route's
    transforms a change is its record's first piece only, and a transform may split it (#207 round 6).
    """
    delivery = running_delivery(tx, attempt)
    approved = None if delivery.state == "reversing" else _approved_changes(tx, delivery, block, attempt)
    changes = _source_changes(tx, delivery, block, attempt) if approved is None else approved.changes
    newer: set[str] = set()
    if is_guarded(tx, delivery):
        newer = _keys_held_newer(tx, delivery.route_id, [(change.key, change.commit_number) for change in changes])
    going = [change for change in changes if change.key not in newer]
    left_out = len(changes) - len(going)
    if approved is None:
        return BlockOfChanges(block, going, left_out)
    return BlockOfChanges(block, going, left_out, approved.kept, approved.undeleted)


def _source_changes(tx: Transaction, delivery: Delivery, block: int, attempt: Started) -> list[Change]:
    """The changes of a block not kept for approval, before the route's transforms; a reverse's as recorded."""
    if delivery.state == "reversing":
        return _recorded_pieces(tx, delivery, block)
    if delivery.content == "changes":
        changes = _version_changes(tx, delivery, block, attempt)
    elif delivery.content == "state":
        changes = _state_changes(tx, delivery, block, attempt)
    elif delivery.kind == "forced":
        changes = _forced_changes(tx, delivery, block, attempt.block_size)
    else:
        changes = _released_changes(tx, delivery, block, attempt.block_size)
    return _with_last_content(tx, delivery, changes)


@dataclass(frozen=True)
class _ApprovedBlock:
    """The kept changes of a block an approver let go: those to send, each as it was kept, and the deletes its destination skips."""

    changes: list[Change]
    kept: dict[str, Approved]
    undeleted: tuple[Change, ...] = ()


def _approved_changes(tx: Transaction, delivery: Delivery, block: int, attempt: Started) -> _ApprovedBlock | None:
    """The block's changes as they were kept, when an approver let them go; None for a delivery nobody had to approve."""
    if delivery.content == "kept":
        return _released_kept_changes(tx, delivery, block, attempt.block_size)
    if "is approved" not in attempt.cache:  # it can't change while the attempt runs: only a held delivery is decided
        attempt.cache["is approved"] = verdicts.approval_of(tx, delivery) == "as kept"
    if not attempt.cache["is approved"]:
        return None
    found = [each for stored in kept.of_whole_delivery(tx, delivery.id, block) for each in stored.changes]
    changes = {
        role: [_as_change(each, Origin(each.version_id, delivery.id)) for each in found if each.role == role]
        for role in ("sent", "undeleted")
    }
    as_kept = {each.change_id: Approved(each) for each in found if each.role == "sent"}
    return _ApprovedBlock(changes["sent"], as_kept, tuple(changes["undeleted"]))


def _as_change(change: KeptChange, origin: Origin) -> Change:
    """The kept change as the sender sends it: with its own change id, key and record."""
    where = (change.block_number, change.row_index, change.commit_number)
    record = dict(change.record or {})
    return Change(change.change_id, change.key, change.op, record, *where, origin, sent_key=change.sent_key)


@dataclass(frozen=True)
class _ReleasedKept:
    """Where a change released as it was kept is: its kept block and row, and the delivery it was taken out of."""

    kept_block_id: UUID
    kept_row: int
    from_delivery_id: UUID
    group_digest: str | None


# In the order they would have gone: of the delivery each was taken out of, its block, and the row in it.
_RELEASED_KEPT = """
    SELECT w.kept_block_id, w.kept_row, coalesce(w.origin_delivery_id, w.delivery_id) AS from_delivery_id, w.group_digest
    FROM fcon.waiting_record w
    JOIN fcon.kept_change_block k ON k.tenant_id = %(tenant_id)s AND k.id = w.kept_block_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = w.delivery_id
    WHERE w.tenant_id = %(tenant_id)s AND w.released_delivery_id = %(delivery_id)s
    ORDER BY d.commit_number, d.id, k.block_number, k.id, w.kept_row
"""


def _released_kept(tx: Transaction, delivery: Delivery) -> list[_ReleasedKept]:
    """The kept changes released into the delivery, in the order they would have gone without waiting."""
    return tx.fetch_all(_ReleasedKept, _RELEASED_KEPT, {"delivery_id": delivery.id})


def _released_kept_changes(tx: Transaction, delivery: Delivery, block: int, size: int) -> _ApprovedBlock:
    """The kept changes in the released delivery's block `block` of `size` changes."""
    rows = _released_kept(tx, delivery)[block * size : (block + 1) * size]
    blocks = kept.read(tx, {row.kept_block_id for row in rows})
    found = [(row, blocks[row.kept_block_id][row.kept_row]) for row in rows]
    changes = [_as_change(change, Origin(change.version_id, row.from_delivery_id)) for row, change in found]
    return _ApprovedBlock(changes, {change.change_id: Approved(change, row.group_digest) for row, change in found})


@dataclass(frozen=True)
class _TakenOut:
    """A change taken out of a delivery to wait for approval."""

    change_id: str


_TAKEN_OUT = """
    SELECT change_id FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND waits_for = 'approval'
        AND change_id IS NOT NULL
"""


def taken_out(tx: Transaction, delivery_id: UUID) -> set[str]:
    """The change ids an attempt took out of the delivery to wait for approval, whatever was decided of them since.

    A resumed attempt neither sends them nor holds them again (approval-gate, decision 7).
    """
    return {row.change_id for row in tx.fetch_all(_TakenOut, _TAKEN_OUT, {"delivery_id": delivery_id})}


@dataclass(frozen=True)
class _AnswerBlock:
    """A block's recorded answers, as one block of `fcon.delivery_answer` holds them."""

    data: bytes


_ANSWERS = """
    SELECT data FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND block_number = %(block)s
"""
_TAKEN = frozenset({"applied", "already_current"})  # the destination holds the piece: a reverse undoes it


def _recorded_pieces(tx: Transaction, delivery: Delivery, block: int) -> list[Change]:
    """The pieces the destination took in the delivery's block `block`, as the ledger recorded them, for a reverse.

    The route's transforms never run again (route-transforms task 3.3): each piece goes back with
    the key and record it was sent with.
    """
    pieces: list[Change] = []
    for stored in tx.fetch_all(_AnswerBlock, _ANSWERS, {"delivery_id": delivery.id, "block": block}):
        for row, answer in enumerate(record.fields for record in decode_records(stored.data)):
            if answer["outcome"] not in _TAKEN:
                continue
            payload: dict[str, Any] = json.loads(str(answer["payload"])) or {}
            key = str(answer["key"])
            pieces.append(
                Change(
                    str(answer["change_id"]),
                    key,
                    answer["op"],
                    payload,
                    block,
                    row,
                    delivery.commit_number,
                    sent_key=str(answer.get("sent_key") or key),
                )
            )
    return pieces


def _with_last_content(tx: Transaction, delivery: Delivery, changes: list[Change]) -> list[Change]:
    """The changes with each delete carrying its key's last stored content, for the route's transforms (decision 2).

    The content is the delivery's slice as of the commit before the delete's own, read once per
    commit of the block and only for its deletes' keys, and kept no longer than the block; a key
    the slice did not hold then is looked for in the slices the version's records moved from, as a
    delete noted in the whole slice for a record held in another (#207); one held in none keeps
    only its key. Raises `SnapshotError` when that state can no longer be read.
    """
    deletes = [change for change in changes if change.op == "delete"]
    if not deletes:
        return changes
    dataset = dataset_of(tx, delivery.dataset_id)
    slices = [delivery.partition_id, *_moved_from(tx, delivery)]
    keys_by_commit: dict[int, set[str]] = {}
    for change in deletes:
        keys_by_commit.setdefault(change.commit_number - 1, set()).add(change.key)
    contents: dict[int, dict[str, dict[str, Any]]] = {}
    for before, keys in keys_by_commit.items():
        found: dict[str, dict[str, Any]] = {}
        for partition_id in slices:
            left = keys - found.keys()
            if left:
                found |= slice_records_as_of(tx, dataset, partition_id, left, before)
        contents[before] = found
    return [
        replace(change, fields=contents[change.commit_number - 1].get(change.key, change.fields))
        if change.op == "delete"
        else change
        for change in changes
    ]


@dataclass(frozen=True)
class _MovedFrom:
    """The slices a version's records moved from."""

    moved_from_partition_ids: list[UUID]


_MOVED_FROM = "SELECT moved_from_partition_ids FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def _moved_from(tx: Transaction, delivery: Delivery) -> list[UUID]:
    """The slices the records of the delivery's version moved from, as its seal noted them; none for a state."""
    found = tx.fetch_one(_MovedFrom, _MOVED_FROM, {"id": delivery.version_id})
    return [] if found is None else found.moved_from_partition_ids


def is_guarded(tx: Transaction, delivery: Delivery) -> bool:
    """Whether the stale-overwrite guard applies: never to a state sent to a route replacing whole slices (round 3)."""
    return not (delivery.content == "state" and route(tx, delivery.route_id).replaces_slices)


def block_count(tx: Transaction, attempt: Started) -> int:
    """How many blocks the delivery sends in all, those done already too."""
    return _block_count(tx, running_delivery(tx, attempt), attempt)


def count_changes(tx: Transaction, attempt: Started, *, deletes_only: bool) -> int:
    """How many changes the delivery carries before the route's transforms, or how many of them are deletes."""
    delivery = running_delivery(tx, attempt)
    if delivery.content == "changes":
        changes = _all_changes(tx, delivery, attempt)
        return sum(change.op == "delete" for change in changes) if deletes_only else len(changes)
    if delivery.content == "state":  # what the slice has, never a delete
        return 0 if deletes_only else len(state_of(tx, delivery, attempt.cache))
    return _record_count(tx, delivery)  # each may be one: read as it is sent


def _block_count(tx: Transaction, delivery: Delivery, attempt: Started) -> int:
    """How many blocks the delivery sends; a state's, as its first attempt kept it."""
    if delivery.content == "changes":
        return -(-len(_all_changes(tx, delivery, attempt)) // attempt.block_size)
    if delivery.block_count is not None:
        return delivery.block_count
    if delivery.content == "kept":
        rows = len(_released_kept(tx, delivery))
    else:
        rows = (
            len(state_of(tx, delivery, attempt.cache)) if delivery.content == "state" else _record_count(tx, delivery)
        )
    return -(-rows // attempt.block_size)


def _record_count(tx: Transaction, delivery: Delivery) -> int:
    """How many records a records delivery lists: those released into it, or a forced one's keys."""
    if delivery.kind == "forced":
        return len(forcing.forced_keys(tx, delivery.id))
    return len(_released(tx, delivery))


@dataclass(frozen=True)
class _RecordsBlock:
    """One records block of a version: its number in the read, its left-out rows and its bytes."""

    number: int
    left_out_rows: list[int]
    data: bytes


_RECORDS_BLOCKS = """
    SELECT number, left_out_rows, data FROM fcon.record_block
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND kind = 'records' ORDER BY number
"""


def _records_of_version(tx: Transaction, version_id: UUID | None) -> Iterator[tuple[int, int, BlockRecord]]:
    """The version's records in the order the read wrote them, those left out aside: each one's block, row and record."""
    for stored in tx.fetch_all(_RecordsBlock, _RECORDS_BLOCKS, {"version_id": version_id}):
        left_out = set(stored.left_out_rows)
        for row, record in enumerate(decode_records(stored.data)):
            if row not in left_out:
                yield stored.number, row, record


def keys_of_version(tx: Transaction, dataset_id: UUID, version_id: UUID) -> list[str]:
    """The key of every record the version changes."""
    key_field = dataset_of(tx, dataset_id).key_field
    return [record_key(record.fields, key_field) for _, _, record in _records_of_version(tx, version_id)]


def _change(key: str, record: BlockRecord, key_field: str, where: tuple[int, int], commit_number: int) -> Change:
    """The change a stored record makes: a delete of its key, or an upsert of its fields."""
    if record.is_deleted:
        return Change(change_id(key), key, "delete", {key_field: key}, *where, commit_number)
    return Change(change_id(key), key, "upsert", dict(record.fields), *where, commit_number)


def _all_changes(tx: Transaction, delivery: Delivery, attempt: Started) -> list[Change]:
    """Every change of the delivery's version, in the order the read wrote them; read once per attempt."""
    if "changes" not in attempt.cache:
        key_field = dataset_of(tx, delivery.dataset_id).key_field
        attempt.cache["changes"] = [
            _change(record_key(record.fields, key_field), record, key_field, (number, row), delivery.commit_number)
            for number, row, record in _records_of_version(tx, delivery.version_id)
        ]
    found: list[Change] = attempt.cache["changes"]
    return found


def _version_changes(tx: Transaction, delivery: Delivery, block: int, attempt: Started) -> list[Change]:
    """The changes of the delivery's block `block`: the route's `batch-size` of them, in the read's order.

    Each points to its record in the version's own records block and row.
    """
    size = attempt.block_size
    return _all_changes(tx, delivery, attempt)[block * size : (block + 1) * size]


def _state_changes(tx: Transaction, delivery: Delivery, block: int, attempt: Started) -> list[Change]:
    """The upserts of the slice's records in the delivery's block `block`, read once per attempt."""
    size = attempt.block_size
    rows = state_of(tx, delivery, attempt.cache)[block * size : (block + 1) * size]
    commit = delivery.commit_number
    return [Change(change_id(key), key, "upsert", fields, block, row, commit) for row, (key, fields) in enumerate(rows)]


@dataclass(frozen=True)
class _Released:
    """A record released into a delivery: its key, where it is kept, and its own commit.

    One taken out of a version's changes points to that version's block and row; one taken out of a
    slice's state is read from the slice as of that state's commit (`from_delivery_id`).
    """

    key: str
    version_id: UUID | None
    block_number: int
    row_index: int
    commit_number: int
    number: int | None
    state: str | None
    from_delivery_id: UUID
    from_state: bool


_RELEASED = """
    SELECT w.key, w.version_id, w.block_number, w.row_index, coalesce(v.commit_number, d.commit_number)
        AS commit_number, v.number, v.state, d.id AS from_delivery_id, d.content = 'state' AS from_state
    FROM fcon.waiting_record w
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    WHERE w.tenant_id = %(tenant_id)s AND w.released_delivery_id = %(delivery_id)s
    UNION ALL
    SELECT s.key, s.version_id, s.block_number, s.row_index, coalesce(v.commit_number, d.commit_number)
        AS commit_number, v.number, v.state, s.delivery_id AS from_delivery_id,
        d.content = 'state' AS from_state
    FROM fcon.set_aside_record s
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    WHERE s.tenant_id = %(tenant_id)s AND s.released_delivery_id = %(delivery_id)s
    ORDER BY key, commit_number, from_delivery_id
"""
_ONE_BLOCK = """
    SELECT number, left_out_rows, data FROM fcon.record_block
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND number = %(number)s AND kind = 'records'
"""


def _released(tx: Transaction, delivery: Delivery) -> list[_Released]:
    """The records released into the delivery, in key order."""
    return tx.fetch_all(_Released, _RELEASED, {"delivery_id": delivery.id})


def _released_changes(tx: Transaction, delivery: Delivery, block: int, size: int) -> list[Change]:
    """The changes of the released records in the delivery's block `block` of `size` records."""
    key_field = dataset_of(tx, delivery.dataset_id).key_field
    states: dict[UUID, dict[str, dict[str, Any]]] = {}
    changes: list[Change] = []
    for released in _released(tx, delivery)[block * size : (block + 1) * size]:
        where = (released.block_number, released.row_index)
        origin = Origin(released.version_id, released.from_delivery_id)
        if released.from_state:
            fields = _from_state(tx, released, states)
            changes.append(
                Change(change_id(released.key), released.key, "upsert", fields, *where, released.commit_number, origin)
            )
            continue
        if released.state != "sealed":
            raise RecordsGoneError(
                f"the record {released.key} is in version {released.number}, which is {released.state}"
            )
        params = {"version_id": released.version_id, "number": released.block_number}
        stored = tx.fetch_one(_RecordsBlock, _ONE_BLOCK, params)
        if stored is None:  # pragma: no cover - a version's blocks go only when it expires, refused before
            raise LookupError(f"the block of {released.key} is gone")
        record = decode_records(stored.data)[released.row_index]
        changes.append(replace(_change(released.key, record, key_field, where, released.commit_number), origin=origin))
    return changes


def _from_state(tx: Transaction, released: _Released, states: dict[UUID, dict[str, dict[str, Any]]]) -> dict[str, Any]:
    """The fields of a record taken out of a slice's state, read from the slice as of that state's commit.

    Raises `RecordsGoneError` when the slice can no longer be read so, or no longer holds the key.
    """
    if released.from_delivery_id not in states:
        source = ledger.read(tx, released.from_delivery_id)
        try:
            states[released.from_delivery_id] = dict(state_of(tx, source, {}))
        except SnapshotError as err:
            raise RecordsGoneError(f"the record {released.key} cannot be read: {err}") from None
    fields = states[released.from_delivery_id].get(released.key)
    if fields is None:
        raise RecordsGoneError(
            f"the record {released.key} is no longer in its slice at commit {released.commit_number}"
        )
    return fields


def _forced_changes(tx: Transaction, delivery: Delivery, block: int, size: int) -> list[Change]:
    """The changes of the forced delivery's block `block` of `size` keys: each record's current copy.

    Each carries the delivery's commit, or its own when newer: read as current when sent, it is as
    new as every commit sealed before the force push. So a route that decided at a later commit to
    send nothing of it (an old transform's `Delete()` in a restart) still gets it, and a copy of a
    commit newer than the delivery's keeps that commit, so the route's check still compares it right.

    A record no longer present is left out, and one moved to another slice since, as its block is
    labelled with the delivery's slice: the move's own delivery carries it. Raises `RecordsGoneError` for one whose version is no
    longer kept. Each version is read once for all its keys (code review, finding 2).
    """
    key_field = dataset_of(tx, delivery.dataset_id).key_field
    keys = forcing.forced_keys(tx, delivery.id)[block * size : (block + 1) * size]
    copies = forcing.current_copies(tx, delivery.dataset_id, keys, delivery.partition_id)
    for copy in copies:
        if copy.state != "sealed":
            raise RecordsGoneError(f"the record {copy.key} is in version {copy.number}, which is {copy.state}")
    wanted: dict[UUID, set[str]] = {}
    for copy in copies:
        wanted.setdefault(copy.version_id, set()).add(copy.key)
    rows = {
        version_id: _rows_of(tx, version_id, version_keys, key_field) for version_id, version_keys in wanted.items()
    }
    changes: list[Change] = []
    for copy in copies:
        found = rows[copy.version_id].get(copy.key)
        if found is None:  # pragma: no cover - record state names the version that changed the record
            raise LookupError(f"the record {copy.key} is not in the version that last changed it")
        number, row, record = found
        commit = max(copy.commit_number, delivery.commit_number)  # as new as every commit sealed before it was made
        change = _change(copy.key, record, key_field, (number, row), commit)
        changes.append(replace(change, origin=Origin(copy.version_id, delivery.id)))
    return changes


def _rows_of(
    tx: Transaction, version_id: UUID, keys: set[str], key_field: str
) -> dict[str, tuple[int, int, BlockRecord]]:
    """The version's last row of each of the keys, those left out aside: by key, its block, row and record.

    One pass over the version's blocks; only the key column is read of a block that holds none of them.
    """
    found: dict[str, tuple[int, int, BlockRecord]] = {}
    for stored in tx.fetch_all(_RecordsBlock, _RECORDS_BLOCKS, {"version_id": version_id}):
        left_out = set(stored.left_out_rows)
        last: dict[str, int] = {}
        for row, value in enumerate(decode_column(stored.data, key_field)):
            if str(value) in keys and row not in left_out:
                last[str(value)] = row
        if last:
            records = decode_records(stored.data)
            found |= {key: (stored.number, row, records[row]) for key, row in last.items()}
    return found


@dataclass(frozen=True)
class _ChangeId:
    """A change's id, as a query gives it."""

    change_id: str


# A row marked deleted counts: a late upsert never brings a deleted record back (round 2).
_NEWER = """
    SELECT x.change_id FROM fcon.cross_reference x
    JOIN unnest(%(change_ids)s::text[], %(commits)s::bigint[]) AS c (change_id, commit_number)
        ON c.change_id = x.change_id
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.applied_commit > c.commit_number
"""


@dataclass(frozen=True)
class _Key:
    """A record's key, as a query gives it."""

    key: str


# The keys any of whose pieces the route holds applied at a later commit; a row marked deleted counts.
_NEWER_KEYS = """
    SELECT DISTINCT x.key FROM fcon.cross_reference x
    JOIN unnest(%(keys)s::text[], %(commits)s::bigint[]) AS c (key, commit_number) ON c.key = x.key
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.applied_commit > c.commit_number
"""


def _keys_held_newer(tx: Transaction, route_id: UUID, changes: Sequence[tuple[str, int]]) -> set[str]:
    """The keys of which the route already holds a piece applied at a commit above the change's own."""
    params = {"route_id": route_id, "keys": [key for key, _ in changes], "commits": [commit for _, commit in changes]}
    return {row.key for row in tx.fetch_all(_Key, _NEWER_KEYS, params)}


def held_newer(tx: Transaction, route_id: UUID, changes: Sequence[tuple[str, int]]) -> set[str]:
    """The `change_id`s the route already holds applied at a commit above each change's own."""
    params = {
        "route_id": route_id,
        "change_ids": [change for change, _ in changes],
        "commits": [commit for _, commit in changes],
    }
    return {row.change_id for row in tx.fetch_all(_ChangeId, _NEWER, params)}


@dataclass(frozen=True)
class _Piece:
    """A piece of a key sent on a route, and the destination's id of it."""

    change_id: str
    destination_id: str | None


_PIECES = """
    SELECT change_id, destination_id FROM fcon.cross_reference
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND key = %(key)s AND NOT is_deleted
    ORDER BY change_id
"""


def stored_pieces(tx: Transaction, route_id: UUID, key: str) -> dict[str, str | None]:
    """The pieces of the key the route holds, not deleted, each `change_id` with its destination id (`fcon_sdk.core.route_pieces`)."""
    return {
        piece.change_id: piece.destination_id
        for piece in tx.fetch_all(_Piece, _PIECES, {"route_id": route_id, "key": key})
    }
