"""The current-state snapshot: a slice, or one record, as it was at a dataset's commit number N.

Stored-versions design decisions 8 and 9, § Tables (`snapshot_base`, `snapshot_block`,
`snapshot_pin`). Reading as of N takes the slice's newest base at or below N (none: empty at
commit 0; one that expired fails the read), then applies in commit order the sealed versions of
the slice above the base, and the moves out of it: a record that moved to another slice leaves
this one at that commit (decision 8). What it cannot read exactly, it refuses, naming why
(`SnapshotError`), never giving newer state. Compaction (`compact`) builds a new base aside,
without the sealing lock, and swaps it in whole; a replaced base expires once no pin (`add_pin`)
needs it: its blocks are removed and its row kept, so the bases' own rows say what can still be
read, never the audit log. Sealing writes the versions this reads; the `fcon data record
--as-of` command calls `record_as_of`. A sealed version found missing stored blocks is marked lost
where it is found, with its deliveries, and the read refused (`VersionLostError`; issue 267).
"""

from collections.abc import Collection, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import business_name
from fcon_server.data.blocks import BlockRecord, decode_records, encode_records
from fcon_server.data.partitions import Partition
from fcon_server.data.versions import (
    Dataset,
    StoredBlock,
    VersionState,
    blocks_there,
    check_version_blocks,
    mark_if_blocks_missing,
    stored_blocks,
)
from fcon_server.store.context import Context
from fcon_server.store.errors import AlreadyExistsError, ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import SNAPSHOT_BASE, SNAPSHOT_PIN
from fcon_server.store.transaction import Store, Transaction

type Content = dict[str, dict[str, Any]]  # each key's fields


class SnapshotError(Exception):
    """A slice that cannot be read exactly as of the commit asked; the message says why."""


class VersionLostError(SnapshotError):
    """A version found missing stored blocks, and marked lost in the transaction that found it.

    `version_id` names it, so that where that transaction rolls back the mark is made again in one
    of its own (`mark_again`, lost-versions-at-use design decision 2).
    """

    def __init__(self, version_id: UUID, message: str) -> None:
        super().__init__(message)
        self.version_id = version_id


_WHAT_TO_DO = "the slice's state can't be read past it; see the runbook's A version lost"


def mark_again(store: Store, context: Context, err: SnapshotError) -> None:
    """Marks again, in a transaction of its own, the version a rolled-back transaction found lost; any other refusal is left."""
    if isinstance(err, VersionLostError):
        check_version_blocks(store, context, err.version_id)


@contextmanager
def marking_lost(store: Store, context: Context) -> Generator[None]:
    """Around a use's own transaction: a version it found lost is marked again once that transaction rolled back."""
    try:
        yield
    except SnapshotError as err:
        mark_again(store, context, err)
        raise


@dataclass(frozen=True)
class _Kept:
    """A version's number, commit and stored blocks, as its row keeps them."""

    number: int
    commit_number: int
    state: VersionState
    block_count: int


_KEPT = """
    SELECT number, commit_number, state, block_count FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def whole_or_lost(tx: Transaction, version_id: UUID | None) -> None:
    """Checks, before a use, that a sealed version's stored blocks are all there; marks it lost and raises when not.

    Counts without a lock; only a version found short is locked, counted again and marked
    (lost-versions-at-use design decision 1). A version lost already is refused too, and its
    deliveries not yet marked are marked. Raises `VersionLostError` naming the version and what to
    do; a version neither sealed nor lost (open, cleaned up, expired), or none, is left to the use.
    """
    kept = tx.fetch_one(_Kept, _KEPT, {"id": version_id})
    if version_id is None or kept is None or kept.state not in {"sealed", "lost"}:
        return
    if kept.state == "sealed" and blocks_there(tx, version_id) == kept.block_count:
        return
    mark_if_blocks_missing(tx, version_id)
    raise VersionLostError(
        version_id,
        f"version {kept.number} (commit {kept.commit_number}) is lost: its stored records are gone; {_WHAT_TO_DO}",
    )


@dataclass(frozen=True)
class RecordAsOf:
    """One record as it was at a commit: its key, the business name of its slice then, and its fields."""

    key: str
    slice_name: str
    fields: dict[str, object]


@dataclass(frozen=True)
class _LastCommit:
    """A dataset's last commit number."""

    last_commit_number: int


_LAST_COMMIT = """
    SELECT last_commit_number FROM fcon.dataset_progress
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
"""


def last_commit(tx: Transaction, dataset: Dataset) -> int:
    """The dataset's last commit number; 0 before its first seal."""
    found = tx.fetch_one(_LastCommit, _LAST_COMMIT, {"dataset_id": dataset.id})
    return 0 if found is None else found.last_commit_number


def _check_commit(tx: Transaction, dataset: Dataset, commit_number: int) -> None:
    """Refuses a commit number the dataset has not reached, or one below 0."""
    if commit_number < 0:
        raise SnapshotError(f"commit {commit_number} is below 0, the dataset's state before its first commit")
    last = last_commit(tx, dataset)
    if commit_number > last:
        raise SnapshotError(f"commit {commit_number} is above the dataset's last commit, {last}")


def _fields(record: BlockRecord) -> dict[str, Any]:
    """A record's fields without the nulls a block gives a field the record lacked."""
    return {name: value for name, value in record.fields.items() if value is not None}


@dataclass(frozen=True)
class _Base:
    """A slice's base: its id, the commit it is as of, its state, and how many blocks hold its content."""

    id: UUID
    commit_number: int
    state: str
    block_count: int


@dataclass(frozen=True)
class _BaseBlock:
    """One block of a base's content."""

    data: bytes


# A base being built is not one yet; an expired one is kept so a read it served fails naming it.
_BASE = """
    SELECT id, commit_number, state, block_count FROM fcon.snapshot_base
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state <> 'building'
        AND commit_number <= %(up_to)s
    ORDER BY commit_number DESC LIMIT 1
"""
_BASE_BLOCKS = """
    SELECT data FROM fcon.snapshot_block WHERE tenant_id = %(tenant_id)s AND base_id = %(base_id)s ORDER BY number
"""


def _base_content(  # noqa: PLR0913  # the slice and commit to read, and the keys to keep of it
    tx: Transaction, dataset: Dataset, name: str, partition_id: UUID, up_to: int, wanted: Collection[str] | None
) -> tuple[int, Content]:
    """The commit and content of the slice's newest base at or below `up_to`; (0, empty) when none.

    Only the `wanted` keys are kept, every key when None. Raises `SnapshotError` when that base
    has expired, or is missing blocks.
    """
    base = tx.fetch_one(_Base, _BASE, {"partition_id": partition_id, "up_to": up_to})
    if base is None:
        return 0, {}
    if base.state == "expired":
        raise SnapshotError(
            f'the base of "{name}" as of commit {base.commit_number} is expired;'
            f" the slice cannot be read as of commit {up_to}"
        )
    blocks = tx.fetch_all(_BaseBlock, _BASE_BLOCKS, {"base_id": base.id})
    if len(blocks) != base.block_count:
        raise SnapshotError(f'the base of "{name}" as of commit {base.commit_number} is missing blocks')
    content: Content = {}
    for block in blocks:
        for record in decode_records(block.data):
            key = record_key(record.fields, dataset.key_field)
            if wanted is None or key in wanted:
                content[key] = _fields(record)
    return base.commit_number, content


@dataclass(frozen=True)
class _TailVersion:
    """A version in a read's tail, with its slice's values and labels to name it."""

    id: UUID
    partition_id: UUID
    number: int
    commit_number: int
    state: VersionState
    block_count: int
    values: dict[str, Any]
    labels: dict[str, str]


# The slice's own versions and those that moved records out of it; at one commit, its own first.
_TAIL = """
    SELECT v.id, v.partition_id, v.number, v.commit_number, v.state, v.block_count, p."values", p.labels
    FROM fcon.version v JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = v.partition_id
    WHERE v.tenant_id = %(tenant_id)s AND v.dataset_id = %(dataset_id)s
        AND v.commit_number > %(after)s AND v.commit_number <= %(up_to)s
        AND (v.partition_id = %(partition_id)s OR %(partition_id)s = ANY(v.moved_from_partition_ids))
    ORDER BY v.commit_number, v.partition_id <> %(partition_id)s
"""


def _check_tail(
    tx: Transaction, dataset: Dataset, tail: list[_TailVersion], blocks: list[StoredBlock], up_to: int
) -> None:
    """Refuses a tail with a version that is not sealed (lost or expired), or that is missing blocks.

    A version missing blocks is marked lost, with its deliveries, before the read is refused.
    """
    for version in tail:
        name = f'version {version.number} of "{business_name(dataset.scheme, version.values, version.labels)}"'
        if version.state == "lost":  # refused as lost, so the deliveries not yet marked are marked again
            raise VersionLostError(
                version.id,
                f"{name} (commit {version.commit_number}) is lost; cannot read as of commit {up_to}; {_WHAT_TO_DO}",
            )
        if version.state != "sealed":
            raise SnapshotError(
                f"{name} (commit {version.commit_number}) is {version.state}; cannot read as of commit {up_to}"
            )
        if sum(1 for block in blocks if block.version_id == version.id) != version.block_count:
            mark_if_blocks_missing(tx, version.id)
            raise VersionLostError(
                version.id,
                f"{name} (commit {version.commit_number}) is lost: its stored records are gone; {_WHAT_TO_DO}",
            )


def _apply(  # noqa: PLR0913  # the version's block, the content it changes, and the keys kept of it
    dataset: Dataset,
    partition_id: UUID,
    version: _TailVersion,
    block: StoredBlock,
    content: Content,
    wanted: Collection[str] | None,
) -> None:
    """Applies one records block of a tail version to the slice's content, for the `wanted` keys (every key when None).

    A block of the slice's own version puts each record's content, or removes a deleted record; one
    of another slice's version removes the records that moved from this slice. Left-out rows are
    not part of the version.
    """
    is_own = version.partition_id == partition_id
    left_out = set(block.left_out_rows)
    for index, record in enumerate(decode_records(block.data)):
        if index in left_out:
            continue
        key = record_key(record.fields, dataset.key_field)
        if wanted is not None and key not in wanted:
            continue
        if is_own and not record.is_deleted:
            content[key] = _fields(record)
        elif is_own or record.moved_from == partition_id:
            content.pop(key, None)


def _as_of(
    tx: Transaction, dataset: Dataset, partition: Partition, up_to: int, wanted: Collection[str] | None = None
) -> Content:
    """The slice's content as of commit `up_to`, once that commit is checked: base, then tail; only `wanted` keys when given."""
    name = business_name(dataset.scheme, partition.values, partition.labels)
    after, content = _base_content(tx, dataset, name, partition.id, up_to, wanted)
    params = {"dataset_id": dataset.id, "partition_id": partition.id, "after": after, "up_to": up_to}
    tail = tx.fetch_all(_TailVersion, _TAIL, params)
    blocks = stored_blocks(tx, [version.id for version in tail])
    _check_tail(tx, dataset, tail, blocks, up_to)
    for version in tail:
        for block in blocks:
            if block.version_id == version.id and block.kind == "records":
                _apply(dataset, partition.id, version, block, content, wanted)
    return content


_PARTITIONS = """
    SELECT id, dataset_id, "values", values_key, starts_at, ends_at, labels, last_version_number, row_version
    FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
    ORDER BY starts_at NULLS FIRST, values_key
"""


def _partitions(tx: Transaction, dataset: Dataset) -> list[Partition]:
    """Every slice of the dataset, in time order."""
    return tx.fetch_all(Partition, _PARTITIONS, {"dataset_id": dataset.id})


def _partition(tx: Transaction, dataset: Dataset, partition_id: UUID) -> Partition:
    """The dataset's slice of this id; raises `LookupError` for one that is not the dataset's."""
    found = [partition for partition in _partitions(tx, dataset) if partition.id == partition_id]
    if not found:
        raise LookupError(f"the dataset has no slice {partition_id}")
    return found[0]


def slice_as_of(store: Store, context: Context, dataset: Dataset, partition_id: UUID, commit_number: int) -> Content:
    """The slice's records as of the dataset's commit `commit_number`: each key with its fields.

    Raises `SnapshotError` for a commit the dataset has not reached, and when a version or base
    the read needs is no longer kept; `LookupError` for a slice that is not the dataset's. A version
    found lost stays marked, though the read's transaction rolls back.
    """
    with marking_lost(store, context), store.transaction(context) as tx:
        return content_as_of(tx, dataset, partition_id, commit_number)


def content_as_of(tx: Transaction, dataset: Dataset, partition_id: UUID, commit_number: int) -> Content:
    """`slice_as_of` inside the caller's transaction, for a delivery that sends a slice's state."""
    _check_commit(tx, dataset, commit_number)
    return _as_of(tx, dataset, _partition(tx, dataset, partition_id), commit_number)


def slice_records_as_of(
    tx: Transaction, dataset: Dataset, partition_id: UUID, keys: Collection[str], commit_number: int
) -> Content:
    """The records of `keys` the slice held at the dataset's commit `commit_number`, by key; a key it had none of is left out.

    Only those keys are kept while the slice is read, so a few keys of a large slice cost little
    memory. Raises as `content_as_of` does.
    """
    _check_commit(tx, dataset, commit_number)
    return _as_of(tx, dataset, _partition(tx, dataset, partition_id), commit_number, set(keys))


BASE_BLOCK_READS = 10  # a base's block holds as many records as this many of a read's (`BASE_BLOCK_ROWS`)
MOST_BLOCKS = 200  # blocks of a read's size a page has read of slices' states: a million records


@dataclass(frozen=True)
class _Blocks:
    """How many blocks of a read's size a slice's state is read from."""

    count: int


_COUNT_BLOCKS = """
    WITH base AS (
        SELECT commit_number, block_count FROM fcon.snapshot_base
        WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state <> 'building'
            AND commit_number <= %(up_to)s
        ORDER BY commit_number DESC LIMIT 1)
    SELECT (coalesce((SELECT block_count FROM base), 0) * %(base_block)s + coalesce(sum(v.block_count), 0))::bigint AS count
    FROM fcon.version v
    WHERE v.tenant_id = %(tenant_id)s AND v.dataset_id = %(dataset_id)s
        AND v.commit_number > coalesce((SELECT commit_number FROM base), 0) AND v.commit_number <= %(up_to)s
        AND (v.partition_id = %(partition_id)s OR %(partition_id)s = ANY(v.moved_from_partition_ids))
"""


def blocks_as_of(tx: Transaction, dataset: Dataset, partition_id: UUID, commit_number: int) -> int:
    """How many blocks reading the slice as of the commit takes, before any is read: for a page to stay under `MOST_BLOCKS`."""
    params = {"dataset_id": dataset.id, "partition_id": partition_id, "up_to": commit_number}
    found = tx.fetch_one(_Blocks, _COUNT_BLOCKS, {**params, "base_block": BASE_BLOCK_READS})
    if found is None:  # pragma: no cover - an aggregate gives one row
        raise LookupError(partition_id)
    return found.count


def record_as_of(store: Store, context: Context, dataset: Dataset, key: str, commit_number: int) -> RecordAsOf | None:
    """The record of this key as it was at the dataset's commit `commit_number`; None when not in it then.

    It reads each slice of the dataset as of that commit until one holds the key: fine for a
    developer's command, too slow for a page over a large dataset. Raises `SnapshotError` as
    `slice_as_of` does, for any slice it reads, a version found lost marked as there.
    """
    with marking_lost(store, context), store.transaction(context) as tx:
        _check_commit(tx, dataset, commit_number)
        for partition in _partitions(tx, dataset):
            content = _as_of(tx, dataset, partition, commit_number)
            if key in content:
                name = business_name(dataset.scheme, partition.values, partition.labels)
                return RecordAsOf(key, name, content[key])
    return None


def records_as_of(tx: Transaction, dataset: Dataset, keys: Sequence[str], commit_number: int) -> Content:
    """The records of `keys` the dataset held at its commit `commit_number`, by key; a key it had none of is left out.

    For a transform's lookups, the keys an attempt has not looked up yet: only those keys are
    kept while each slice is read, so memory goes with the keys, not the dataset. Raises
    `SnapshotError` as `slice_as_of` does, for any slice it reads.
    """
    _check_commit(tx, dataset, commit_number)
    wanted = set(keys)
    found: Content = {}
    for partition in _partitions(tx, dataset):
        found |= _as_of(tx, dataset, partition, commit_number, wanted)
    return found


# -- compaction: a new base, built aside and swapped in whole --------------------------------------

BASE_BLOCK_ROWS = 50_000  # records per block of a base: ten of a read's blocks (`reading.BLOCK_SIZE`)


@dataclass(frozen=True)
class _CurrentBase:
    """A slice's current base: its id, the commit it is as of, and its row version for the swap."""

    id: UUID
    commit_number: int
    row_version: int


@dataclass(frozen=True)
class BuiltBase:
    """A base built and not yet swapped in: its id, its number of blocks, and the base it replaces."""

    id: UUID
    commit_number: int
    block_count: int
    replaces: _CurrentBase | None


_CURRENT_BASE = """
    SELECT id, commit_number, row_version FROM fcon.snapshot_base
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(partition_id)s AND state = 'current'
"""


def _start_base(
    tx: Transaction, dataset: Dataset, partition_id: UUID, commit_number: int | None
) -> tuple[Content, BuiltBase]:
    """The slice's content as of the commit, and its new base's row, inserted as `building`.

    The commit is the dataset's last when None. Raises `SnapshotError` for a commit the dataset has
    not reached, or one no newer than the slice's current base.
    """
    up_to = last_commit(tx, dataset) if commit_number is None else commit_number
    _check_commit(tx, dataset, up_to)
    partition = _partition(tx, dataset, partition_id)
    current = tx.fetch_one(_CurrentBase, _CURRENT_BASE, {"partition_id": partition_id})
    if current is not None and up_to <= current.commit_number:
        name = business_name(dataset.scheme, partition.values, partition.labels)
        raise SnapshotError(f'the base of "{name}" is as of commit {current.commit_number} already')
    content = _as_of(tx, dataset, partition, up_to)
    values = {"dataset_id": dataset.id, "partition_id": partition_id, "commit_number": up_to, "state": "building"}
    row = tx.insert(SNAPSHOT_BASE, values)
    return content, BuiltBase(cast(UUID, row["id"]), up_to, 0, current)


_NEW_SNAPSHOT_BLOCK = """
    CREATE TEMPORARY TABLE new_snapshot_block (
        tenant_id text NOT NULL, id uuid NOT NULL, base_id uuid NOT NULL, number integer NOT NULL,
        row_count integer NOT NULL, data bytea NOT NULL
    ) ON COMMIT DROP
"""
_WRITE_SNAPSHOT_BLOCK = """
    INSERT INTO fcon.snapshot_block (tenant_id, id, base_id, number, row_count, data, created_at, created_by)
    SELECT b.tenant_id, b.id, b.base_id, b.number, b.row_count, b.data, %(stamped_at)s, %(stamped_by)s
    FROM pg_temp.new_snapshot_block b WHERE b.tenant_id = %(tenant_id)s
"""


def _write_base_block(store: Store, context: Context, base_id: UUID, number: int, records: list[BlockRecord]) -> None:
    """Writes one block of a base's content in a transaction of its own, set-based, unaudited (ADR 0022)."""
    with store.transaction(context) as tx:
        tx.execute(_NEW_SNAPSHOT_BLOCK)
        row = (new_id(), base_id, number, len(records), encode_records(records))
        tx.copy_rows("new_snapshot_block", ["id", "base_id", "number", "row_count", "data"], [row])
        tx.execute(_WRITE_SNAPSHOT_BLOCK, tx.stamp())


def build_base(  # noqa: PLR0913  # the block size is a setting beside what to build, not part of it
    store: Store,
    context: Context,
    dataset: Dataset,
    partition_id: UUID,
    commit_number: int | None = None,
    rows_per_block: int = BASE_BLOCK_ROWS,
) -> BuiltBase:
    """Builds a new base of the slice as of the commit (the dataset's last when None), not yet read.

    The base's row is `building` until `swap_base`; its content is written in blocks of
    `rows_per_block` records, in key order, each in a transaction of its own. It never takes the
    sealing lock, so seals go on meanwhile (decision 9). Raises `SnapshotError` for a commit the
    dataset has not reached or no newer than the slice's current base, a version found lost marked
    as a read marks it.
    """
    with marking_lost(store, context), store.transaction(context) as tx:
        content, built = _start_base(tx, dataset, partition_id, commit_number)
    records = [BlockRecord(content[key]) for key in sorted(content)]
    starts = range(0, len(records), rows_per_block)
    for number, start in enumerate(starts, start=1):
        _write_base_block(store, context, built.id, number, records[start : start + rows_per_block])
    return BuiltBase(built.id, built.commit_number, len(starts), built.replaces)


def swap_base(store: Store, context: Context, built: BuiltBase) -> None:
    """Makes the built base its slice's current one, and the one it replaces `replaced`, in one transaction.

    The replaced base names the base and the commit that replaced it.

    Raises `ChangedBySomeoneElseError` when another compaction swapped a base in since this one
    started (the replaced base's row version guards it, and the one current base per slice when
    there was none); the built base is then removed, so two compactions racing never both win.
    """
    try:
        with store.transaction(context) as tx:
            if built.replaces is not None:
                replaced = {
                    "state": "replaced",
                    "replaced_by_base_id": built.id,
                    "replaced_at_commit": built.commit_number,
                }
                tx.update(SNAPSHOT_BASE, {"id": built.replaces.id}, replaced, built.replaces.row_version)
            tx.update(SNAPSHOT_BASE, {"id": built.id}, {"state": "current", "block_count": built.block_count}, 1)
    except (ChangedBySomeoneElseError, AlreadyExistsError) as err:
        with store.transaction(context) as tx:
            _remove_bases(tx, [built.id])
        raise ChangedBySomeoneElseError() from err


def compact(
    store: Store, context: Context, dataset: Dataset, partition_id: UUID, commit_number: int | None = None
) -> UUID:
    """Builds a new base of the slice as of the commit (the dataset's last when None) and swaps it in.

    Then expires the dataset's replaced bases no pin needs. Gives the new base's id. Raises as
    `build_base` and `swap_base` do.
    """
    built = build_base(store, context, dataset, partition_id, commit_number)
    swap_base(store, context, built)
    with store.transaction(context) as tx:
        _expire_unneeded_bases(tx, dataset.id)
    return built.id


# -- pins: commits whose bases are kept ------------------------------------------------------------


def add_pin(store: Store, context: Context, dataset: Dataset, commit_number: int, reason: str) -> UUID:
    """Pins the dataset's commit, so the bases reading as of it needs are kept; gives the pin's id.

    Who pinned it comes from the context, why from `reason`. Raises `SnapshotError` for a commit
    the dataset has not reached.
    """
    with store.transaction(context) as tx:
        _check_commit(tx, dataset, commit_number)
        return pin(tx, dataset.id, commit_number, reason)


def pin(tx: Transaction, dataset_id: UUID, commit_number: int, reason: str) -> UUID:
    """Pins the dataset's commit inside the caller's transaction, unchecked, and gives the pin's id.

    For a commit the caller knows the dataset has reached, such as a delivery's that a seal gave.
    """
    row = tx.insert(SNAPSHOT_PIN, {"dataset_id": dataset_id, "commit_number": commit_number, "reason": reason})
    return cast(UUID, row["id"])


def unpin(tx: Transaction, dataset_id: UUID, pin_id: UUID) -> None:
    """Removes the dataset's pin `pin_id`, then expires the replaced bases no pin needs any more."""
    tx.execute(
        "DELETE FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND id = %(id)s",
        {"dataset_id": dataset_id, "id": pin_id},
    )
    _expire_unneeded_bases(tx, dataset_id)


def remove_pin(store: Store, context: Context, dataset: Dataset, pin_id: UUID) -> None:
    """Removes the pin, then expires the replaced bases of the dataset that no pin needs any more."""
    with store.transaction(context) as tx:
        tx.execute(
            "DELETE FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " AND id = %(id)s",
            {"dataset_id": dataset.id, "id": pin_id},
        )
        _expire_unneeded_bases(tx, dataset.id)


@dataclass(frozen=True)
class _ReplacedBase:
    """A replaced base no pin needs: its id and row version, to expire it."""

    id: UUID
    row_version: int


# A pin at N needs its slice's newest kept base at or below N, so a replaced base is unneeded when
# every pin at or above it has a newer kept base of the slice at or below the pin. A base another
# transaction is expiring is skipped: two sends, or a send and a compaction, finish together.
_UNNEEDED = """
    SELECT b.id, b.row_version FROM fcon.snapshot_base b
    WHERE b.tenant_id = %(tenant_id)s AND b.dataset_id = %(dataset_id)s AND b.state = 'replaced'
        AND NOT EXISTS (
            SELECT FROM fcon.snapshot_pin p
            WHERE p.tenant_id = %(tenant_id)s AND p.dataset_id = b.dataset_id AND p.commit_number >= b.commit_number
                AND NOT EXISTS (
                    SELECT FROM fcon.snapshot_base n
                    WHERE n.tenant_id = %(tenant_id)s AND n.partition_id = b.partition_id
                        AND n.state IN ('current', 'replaced')
                        AND n.commit_number > b.commit_number AND n.commit_number <= p.commit_number))
    FOR UPDATE OF b SKIP LOCKED
"""


_REMOVE_BLOCKS = "DELETE FROM fcon.snapshot_block WHERE tenant_id = %(tenant_id)s AND base_id = ANY(%(ids)s)"


def _remove_bases(tx: Transaction, base_ids: list[UUID]) -> None:
    """Removes these bases, rows and blocks: only for a base still building, which nothing has read."""
    params = {"ids": base_ids}
    tx.execute(_REMOVE_BLOCKS, params)
    tx.execute("DELETE FROM fcon.snapshot_base WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s)", params)


def _expire_unneeded_bases(tx: Transaction, dataset_id: UUID) -> None:
    """Expires the dataset's replaced bases that no pin needs: their blocks removed, their rows kept as `expired`."""
    unneeded = tx.fetch_all(_ReplacedBase, _UNNEEDED, {"dataset_id": dataset_id})
    tx.execute(_REMOVE_BLOCKS, {"ids": [base.id for base in unneeded]})
    for base in unneeded:
        tx.update(SNAPSHOT_BASE, {"id": base.id}, {"state": "expired"}, base.row_version)
