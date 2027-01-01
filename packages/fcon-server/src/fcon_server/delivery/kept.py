"""The changes kept while they wait for approval, each as it would be sent (approval-gate, design decision 3; ADR 0049).

What a person approves is what is sent, whatever changed since, so a waiting change is kept as the
route's transforms made it, with what the destination had, how that was known, and why it waits. The
changes of a delivery's block are one zstd Parquet block of `fcon.kept_change_block` (the format is
`fcon_server.data.blocks`'), written and deleted set-based and **never audited**, since they are
records. `holding` writes them, `sending` reads them back to send them, `fcon holds show` to show them.

A block goes once nothing needs it: each of its changes was rejected or replaced, or is in a
released delivery that has ended, or its whole delivery has. An approval alone deletes nothing: a
paused or retried delivery still sends from it. Whoever ends any of these calls `drop_of_ended` or
`drop_decided` in the same transaction.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, LiteralString
from uuid import UUID

import pyarrow as pa

from fcon_sdk.boundary.records import ABSENT, record_columns, record_in
from fcon_sdk.changes import Op, Record
from fcon_sdk.core.order import DONE_FOR_ORDERING
from fcon_server.data.blocks import read_columns, write_columns
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction

type KnownFrom = Literal["destination", "last sent", "not known"]
"""How what the destination has is known: read from it, taken from what the route last sent, or not at all."""

type ChangeKind = Literal["new", "update", "delete"]
"""What a kept change does at the destination, as a hold's totals count it (decision 9; the owner, 24-Dec-2026)."""

type Role = Literal["sent", "removed", "undeleted"]
"""What an approval does with a kept change: sends it; nothing, as the slice's replacement removes the record; or
nothing, as the destination skips deletes."""


@dataclass(frozen=True)
class KeptChange:
    """A change as it would be sent, where its source record is, and what the approver is shown beside it.

    `key` is the source record's, `sent_key` the one the destination gets. `block_number` and
    `row_index` point to the source record, in `version_id` when it is a version's, as a waiting
    record's do. `current` is what the destination had, None for a record it lacks or one not known,
    which `known_from` tells apart. `rule` names what holds it and `line` is that rule's text, with no
    record's value; `why` holds the values that matched. All three are None for a change that waits
    only with the others. It is record data, so it is left out when printed.
    """

    change_id: str
    key: str
    op: Op
    sent_key: str = field(repr=False)
    record: Record | None = field(repr=False)
    commit_number: int
    block_number: int
    row_index: int
    version_id: UUID | None = None
    current: Record | None = field(default=None, repr=False)
    known_from: KnownFrom = "not known"
    rule: str | None = None
    line: str | None = None
    why: str | None = field(default=None, repr=False)
    role: Role = "sent"
    # Whether the route has the record's cross-reference; None when not told. Kept, so `kind` is the same when
    # a delivery held as one is kept once more (adversarial review, round 3).
    cross_referenced: bool | None = field(default=None, repr=False, compare=False)

    @property
    def kind(self) -> ChangeKind | None:
        """New where the destination lacks the record as far as known, a delete, or an update; None for a delete it skips.

        What the destination has is known when it was read or last sent; otherwise a record the route
        holds no cross-reference of is new.
        """
        if self.role == "undeleted":
            return None
        if self.op == "delete":
            return "delete"
        if self.known_from != "not known":
            return "new" if self.current is None else "update"
        return "new" if self.cross_referenced is False else "update"


_KINDS: tuple[ChangeKind, ...] = ("new", "update", "delete")
_TEXTS = ("change_id", "key", "op", "sent_key", "known_from", "rule", "line", "why", "role")
_NUMBERS = ("commit_number", "block_number", "row_index")
_VERSION = "version_id"
_CROSSED = "cross_referenced"
_SIDES = ("record", "current")  # each side's fields are columns named `<side>:<field>`, so the two never meet


def _side_columns(side: str, records: list[Record | None]) -> list[tuple[Any, Any]]:
    """The records of one side as columns, each an Arrow field beside its array, with the fields each lacks."""
    named = [None if each is None else {f"{side}:{name}": value for name, value in each.items()} for each in records]
    return [(column.with_name(f"{side}{ABSENT}") if column.name == ABSENT else column, array)
            for column, array in record_columns(named)]  # fmt: skip


def encode_kept(changes: Sequence[KeptChange]) -> bytes:
    """The changes as one Parquet block, every value with its type and a field a record lacks still absent."""
    columns = [each for side in _SIDES for each in _side_columns(side, [getattr(change, side) for change in changes])]
    columns += [(pa.field(name, pa.string()), pa.array([getattr(change, name) for change in changes], pa.string()))
                for name in _TEXTS]  # fmt: skip
    columns += [(pa.field(name, pa.int64()), pa.array([getattr(change, name) for change in changes], pa.int64()))
                for name in _NUMBERS]  # fmt: skip
    versions = [None if change.version_id is None else str(change.version_id) for change in changes]
    columns.append((pa.field(_VERSION, pa.string()), pa.array(versions, pa.string())))
    crossed = [change.cross_referenced for change in changes]
    columns.append((pa.field(_CROSSED, pa.bool_()), pa.array(crossed, pa.bool_())))
    return write_columns([each for each, _ in columns], [array for _, array in columns])


def decode_kept(data: bytes) -> list[KeptChange]:
    """The changes of a block, as they were kept; raises `BlockFormatError` for a block it cannot read."""
    table = read_columns(data)
    fields = {side: {each.name: each for each in table.schema if each.name.startswith(f"{side}:")} for side in _SIDES}

    def record(side: str, row: dict[str, Any]) -> Record | None:
        """One side's record of a row, with only the fields it has."""
        found = record_in({**row, ABSENT: row[f"{side}{ABSENT}"]}, fields[side])
        return None if found is None else {name.removeprefix(f"{side}:"): value for name, value in found.items()}

    return [
        KeptChange(
            **{name: row[name] for name in (*_TEXTS, *_NUMBERS)},
            version_id=None if row[_VERSION] is None else UUID(row[_VERSION]),
            cross_referenced=row.get(_CROSSED),  # a block kept before it was has none
            record=record("record", row),
            current=record("current", row),
        )
        for row in table.to_pylist()
    ]


_NEW_BLOCKS = """
    CREATE TEMPORARY TABLE IF NOT EXISTS new_kept_block (
        tenant_id text NOT NULL, id uuid NOT NULL, delivery_id uuid NOT NULL, block_number integer NOT NULL,
        row_count integer NOT NULL, data bytea NOT NULL,
        new_count integer NOT NULL, update_count integer NOT NULL, delete_count integer NOT NULL
    ) ON COMMIT DROP
"""
_KEEP = """
    INSERT INTO fcon.kept_change_block
        (tenant_id, id, created_at, created_by, delivery_id, block_number, row_count, data,
         new_count, update_count, delete_count)
    SELECT k.tenant_id, k.id, %(stamped_at)s, %(stamped_by)s, k.delivery_id, k.block_number, k.row_count, k.data,
        k.new_count, k.update_count, k.delete_count
    FROM pg_temp.new_kept_block k WHERE k.tenant_id = %(tenant_id)s
"""


@dataclass(frozen=True)
class NewKeptBlock:
    """A block to keep, already encoded: the delivery's block its changes are of, how many there are, and of each kind."""

    number: int
    row_count: int
    data: bytes = field(repr=False)
    kinds: Mapping[ChangeKind, int] = field(default_factory=dict[ChangeKind, int])

    @classmethod
    def of(cls, number: int, changes: Sequence[KeptChange]) -> NewKeptBlock:
        """The changes of the delivery's block `number`, encoded."""
        kinds = Counter[ChangeKind](kind for each in changes if (kind := each.kind) is not None)
        return cls(number, len(changes), encode_kept(changes), kinds)


def keep_encoded(tx: Transaction, delivery_id: UUID, blocks: Sequence[NewKeptBlock]) -> list[UUID]:
    """Keeps the encoded blocks of the delivery, set-based, with no audit record; gives their ids, in order."""
    if not blocks:
        return []
    ids = [new_id() for _ in blocks]
    tx.execute(_NEW_BLOCKS)
    columns = ["id", "delivery_id", "block_number", "row_count", "data", "new_count", "update_count", "delete_count"]
    rows = [
        (at, delivery_id, block.number, block.row_count, block.data, *(block.kinds.get(kind, 0) for kind in _KINDS))
        for at, block in zip(ids, blocks, strict=True)
    ]
    tx.copy_rows("new_kept_block", columns, rows)
    tx.execute(_KEEP, tx.stamp())
    tx.execute("DELETE FROM pg_temp.new_kept_block")
    return ids


def keep(tx: Transaction, delivery_id: UUID, blocks: Sequence[tuple[int, Sequence[KeptChange]]]) -> list[UUID]:
    """Keeps the changes of each of the delivery's blocks, by its number; gives the kept blocks' ids, in order."""
    return keep_encoded(tx, delivery_id, [NewKeptBlock.of(number, changes) for number, changes in blocks])


@dataclass(frozen=True)
class KeptBlock:
    """The kept changes of one of a delivery's blocks."""

    id: UUID
    number: int
    changes: list[KeptChange]


@dataclass(frozen=True)
class _Stored:
    """A kept block as it is stored."""

    id: UUID
    number: int
    data: bytes


# Which of a delivery's kept blocks, `k`, keep it as one: those no waiting record names. Those that do keep the
# records taken out of it to wait alone. Every reader and count of a delivery held whole says it with this.
WHOLE_BLOCK: LiteralString = (
    "NOT EXISTS (SELECT FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s AND w.kept_block_id = k.id)"
)


def whole_count(delivery: LiteralString) -> LiteralString:
    """An SQL expression: how many changes the delivery that `delivery` names keeps as one, deletes it skips left out."""
    return (
        "(SELECT coalesce(sum(k.new_count + k.update_count + k.delete_count), 0) FROM fcon.kept_change_block k"  # noqa: S608  # a column the caller names, never input
        " WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = " + delivery + " AND " + WHOLE_BLOCK + ")"
    )


# A `number` of null reads every block.
_OF_WHOLE = (
    """
    SELECT k.id, k.block_number AS number, k.data FROM fcon.kept_change_block k
    WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = %(delivery_id)s
        AND (%(number)s::integer IS NULL OR k.block_number = %(number)s) AND """  # noqa: S608  # the text put in is the module's own
    + WHOLE_BLOCK
    + """
    ORDER BY k.block_number, k.id
"""
)


def of_whole_delivery(tx: Transaction, delivery_id: UUID, number: int | None = None) -> list[KeptBlock]:
    """What is kept of a delivery that waits, or was approved, as one: every block, or only block `number`."""
    found = tx.fetch_all(_Stored, _OF_WHOLE, {"delivery_id": delivery_id, "number": number})
    return [KeptBlock(block.id, block.number, decode_kept(block.data)) for block in found]


@dataclass(frozen=True)
class ApprovedChange:
    """A kept change an approver let go: the delivery it was taken out of, and the digest of the group it waited with."""

    change: KeptChange
    from_delivery_id: UUID
    group: str | None = None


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


def _released(tx: Transaction, delivery_id: UUID) -> list[_ReleasedKept]:
    """The kept changes released into the delivery, in the order they would have gone without waiting."""
    return tx.fetch_all(_ReleasedKept, _RELEASED_KEPT, {"delivery_id": delivery_id})


def released_count(tx: Transaction, delivery_id: UUID) -> int:
    """How many kept changes were released into the delivery."""
    return len(_released(tx, delivery_id))


def approved_block(tx: Transaction, delivery_id: UUID, number: int, size: int, *, whole: bool) -> list[ApprovedChange]:
    """The changes of block `number` of a delivery an approver let go, as they were kept, in the order they go.

    The one reader of what an approval sends, whichever the size of its hold. Of a delivery approved as a whole
    (`whole`), its kept block `number`, the deletes its destination skips among them; of one released from a hold
    of records, the `size` changes of that block among those released into it.
    """
    if whole:
        found = of_whole_delivery(tx, delivery_id, number)
        return [ApprovedChange(each, delivery_id) for block in found for each in block.changes]
    rows = _released(tx, delivery_id)[number * size : (number + 1) * size]
    blocks = read(tx, {row.kept_block_id for row in rows})
    return [
        ApprovedChange(blocks[row.kept_block_id][row.kept_row], row.from_delivery_id, row.group_digest) for row in rows
    ]


@dataclass(frozen=True)
class BlockPlace:
    """Which kept block a delivery's block `number` is, without its data."""

    id: UUID
    number: int


_WHOLE_FROM = (
    """
    SELECT k.id, k.block_number AS number FROM fcon.kept_change_block k
    WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = %(delivery_id)s
        AND (k.block_number, k.id) >= (%(number)s, %(id)s) AND """  # noqa: S608  # the text put in is the module's own
    + WHOLE_BLOCK
    + """
    ORDER BY k.block_number, k.id
"""
)


def whole_blocks_from(tx: Transaction, delivery_id: UUID, number: int, block_id: UUID) -> list[BlockPlace]:
    """The kept blocks of a delivery that waits, or was approved, as one, from block `number` and kept block `block_id` on.

    Gives where each is, not its data, so a caller reads one at a time.
    """
    return tx.fetch_all(BlockPlace, _WHOLE_FROM, {"delivery_id": delivery_id, "number": number, "id": block_id})


_BY_ID = """
    SELECT id, block_number AS number, data FROM fcon.kept_change_block
    WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s)
"""


def read(tx: Transaction, block_ids: Collection[UUID]) -> dict[UUID, list[KeptChange]]:
    """The kept changes of each of these blocks."""
    return {
        block.id: decode_kept(block.data) for block in tx.fetch_all(_Stored, _BY_ID, {"ids": sorted(set(block_ids))})
    }


# A block is still needed while a change of it waits, or is in a released delivery not ended.
_DROP_UNNEEDED = """
    DELETE FROM fcon.kept_change_block k
    WHERE k.tenant_id = %(tenant_id)s AND k.id = ANY(%(ids)s) AND NOT EXISTS (
        SELECT FROM fcon.waiting_record w
        LEFT JOIN fcon.delivery r ON r.tenant_id = %(tenant_id)s AND r.id = w.released_delivery_id
        WHERE w.tenant_id = %(tenant_id)s AND w.kept_block_id = k.id
            AND (w.state = 'waiting' OR (w.state = 'released' AND r.state <> ALL(%(ended)s))))
"""


def drop_decided(tx: Transaction, block_ids: Collection[UUID | None]) -> None:
    """Deletes those of the blocks no change of which still waits, or is still to be sent. None names no block."""
    ids = sorted({each for each in block_ids if each is not None})
    if ids:
        tx.execute(_DROP_UNNEEDED, {"ids": ids, "ended": sorted(DONE_FOR_ORDERING)})


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_OF_ENDED = """
    SELECT id FROM fcon.kept_change_block WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
    UNION
    SELECT kept_block_id FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND released_delivery_id = %(delivery_id)s AND kept_block_id IS NOT NULL
"""


def drop_of_ended(tx: Transaction, delivery_id: UUID) -> None:
    """Deletes what was kept for a delivery that has just ended for good: its own, or what it was released to send.

    A block of records taken out of it stays while one of them waits, or is still to be sent.
    """
    drop_decided(tx, [row.id for row in tx.fetch_all(_Id, _OF_ENDED, {"delivery_id": delivery_id})])


def drop_whole(tx: Transaction, delivery_id: UUID) -> None:
    """Deletes what an earlier hold kept of the whole delivery, before it is kept again."""
    tx.execute(_DROP_WHOLE, {"delivery_id": delivery_id})


_DROP_WHOLE = (
    "DELETE FROM fcon.kept_change_block k WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = %(delivery_id)s AND "  # noqa: S608  # the text put in is the module's own
    + WHOLE_BLOCK
)
