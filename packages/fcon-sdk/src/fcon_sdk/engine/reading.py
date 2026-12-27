"""Reading a dataset in blocks, then its dataset transforms and shape check: the engine's first step (#49 points 2 and 5).

The source is read from the dataset's position (a `Full()` read from the start), slice by slice
when it splits a `Full()` read, or a slice per row through the row's source, each record set to its
row, when the dataset is read from a table (#94); each block's records, deletes and read cursor are kept in the
store's open read, so a read that crashes or fails resumes from its cursor on the next run (#31
point 8). Then, over what was read: the last copy of a key counts, each dataset transform runs
(a record it cannot take is set aside with the reason, design decision 7), the shape check runs
— a dataset read from a table first sets aside a record whose key another row holds (#94) —
(`fcon_sdk.core.shape`), and each record is routed to its slice (`fcon_sdk.core.partitions`).
A complete `Full()` read asks its source, by key, for each stored record it no longer found, as a
worker does (newest-version-wins, design decision 7): one found goes on as read, one the source
says is gone is a checked delete, and one it says nothing about is kept; a source that can't
fetch deletes nothing. Comparing with record state and sealing are `sealing.py`'s.
"""

import json
import traceback
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from fcon_sdk.change_detection import Full
from fcon_sdk.changes import Record, SourceChange
from fcon_sdk.connectors import Context, Source, implements
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.order import last_copies
from fcon_sdk.core.partitions import partition_of, values_key
from fcon_sdk.core.shape import check_records
from fcon_sdk.declarations import Dataset
from fcon_sdk.engine.context import Killed
from fcon_sdk.engine.results import SetAside
from fcon_sdk.engine.store import OpenRead, Store
from fcon_sdk.values import Deleted, Partition, Position, Skip

WHOLE = ""  # the slice key of a read of the whole dataset


@dataclass(frozen=True)
class ReadRecord:
    """A record that goes on to sealing: its key, the stored record (after the transforms), its slice."""

    key: str
    record: Record
    partition: Partition
    partition_key: str


@dataclass(frozen=True)
class ReadOutcome:
    """What a read gave: the records that go on, the keys the source said are gone, and what was set aside.

    `read_keys` are every key read, kept or not, so a `Full()` read deletes none of them.
    `complete` is true when every slice's read ended with its last block, so a `Full()` read
    checked what it lacked: `checked_deletes` are the stored keys its source said are gone then. `positions` are where each slice's read got to, moved at sealing. `failure`
    says why the read failed; then nothing is sealed.
    """

    records: tuple[ReadRecord, ...] = ()
    deleted_keys: tuple[str, ...] = ()
    read_keys: frozenset[str] = frozenset()
    set_aside: tuple[SetAside, ...] = ()
    complete: bool = False
    read_count: int = 0
    positions: tuple[tuple[str, Position], ...] = ()
    failure: str | None = None
    checked_deletes: tuple[str, ...] = ()


type Readers = Callable[[Partition | None], tuple[Source, Context]]
"""The source a slice is read through, with its context."""


def _slices(dataset: Dataset, readers: Readers) -> list[tuple[str, Partition | None]]:
    """The slices to read, by their key: a row's each, the source's own for a `Full()` read it splits, else the whole dataset."""
    if (table := dataset.table) is not None:
        return [(values_key({table.field: row.name}), Partition({table.field: row.name})) for row in table.rows]
    source, ctx = readers(None)
    if isinstance(dataset.change, Full) and implements(source, "partitions"):
        return [(values_key(each.values), each) for each in source.partitions(ctx)]
    return [(WHOLE, None)]


def _owned(dataset: Dataset, partition: Partition | None, records: Sequence[Record]) -> Sequence[Record]:
    """The records, each set to the slice's row when the dataset is read from a table: what a row reads is its own."""
    table = dataset.table
    if table is None or partition is None:
        return records
    return [{**record, table.field: partition.values[table.field]} for record in records]


def _keep(open_read: OpenRead, records: Sequence[Record], deletes: Sequence[Deleted], key_field: str) -> None:
    """Keeps a block's records and deletes; the last the read says of a record counts, so each undoes the other's before it."""
    gone, given = {each.key for each in deletes}, {str(record.get(key_field)) for record in records}
    if gone:
        open_read.records[:] = [each for each in open_read.records if str(each.get(key_field)) not in gone]
    open_read.deletes[:] = [each for each in open_read.deletes if each.key not in given]
    open_read.records.extend(records)
    open_read.deletes.extend(deletes)


def _read_blocks(store: Store, dataset: Dataset, readers: Readers) -> OpenRead:
    """Reads every slice not finished yet into the dataset's open read, resuming each from its cursor.

    Raises what the source raises; the open read keeps what its blocks gave until then.
    """
    open_read = store.open_reads.setdefault(dataset.name, OpenRead())
    for slice_key, partition in _slices(dataset, readers):
        if slice_key in open_read.finished:
            continue
        start = None if isinstance(dataset.change, Full) else store.positions.get((dataset.name, slice_key))
        saw_last = False
        source, ctx = readers(partition)
        for block in source.read(ctx, open_read.cursors.get(slice_key, start), partition):
            _keep(open_read, _owned(dataset, partition, block.records), block.deletes, dataset.key_field)
            if block.cursor is not None:  # a block without a cursor leaves where the read got to
                open_read.cursors[slice_key] = block.cursor
            if block.last:
                saw_last = True
                break
        open_read.finished[slice_key] = saw_last
    return open_read


def _check_missing(store: Store, dataset: Dataset, readers: Readers, open_read: OpenRead) -> list[str]:
    """Asks the source for each stored record a complete `Full()` read lacked; gives the keys it said are gone.

    The records it found are added to the read's records, each set to its row for a table's slice.
    A key of a slice this read did not read, or whose source can't fetch, is left as it is; one a
    block said is deleted is not missing: that is the source's own word, as on a worker. An empty
    list asks nothing, unless the dataset allows one: sealing then refuses it as a worker does,
    before any fetch could make it look less empty.
    """
    if not (isinstance(dataset.change, Full) and open_read.finished and all(open_read.finished.values())):
        return []
    if not open_read.records and not dataset.allow_empty:
        return []
    read = {str(record.get(dataset.key_field)) for record in open_read.records} | {
        each.key for each in open_read.deletes
    }
    slices = dict(_slices(dataset, readers))
    lacked: dict[str, list[str]] = {}
    for key, state in store.dataset_state(dataset.name).items():
        slice_key = WHOLE if WHOLE in slices else state.partition_key
        if state.present and key not in read and slice_key in slices:
            lacked.setdefault(slice_key, []).append(key)
    gone: list[str] = []
    for slice_key, keys in lacked.items():
        source, ctx = readers(slices[slice_key])
        if not implements(source, "fetch"):
            continue
        for block in source.fetch(ctx, keys):
            found = [record for record in block.records if str(record.get(dataset.key_field)) in keys]
            open_read.records.extend(_owned(dataset, slices[slice_key], found))
            gone += [each.key for each in block.deletes if each.key in keys]
    return gone


def _keyed(records: Iterable[Record], key_field: str) -> tuple[list[Record], list[SetAside]]:
    """The records that have their key, and the rest set aside."""
    keyed: list[Record] = []
    without: list[SetAside] = []
    for record in records:
        if record.get(key_field) is None:
            without.append(SetAside("(no key)", f"the record has no {key_field}, the dataset's key"))
        else:
            keyed.append(record)
    return keyed, without


def key_held_elsewhere(key: str, holder: object, field: str) -> str:
    """Why a record of a table's row is set aside: its key is another row's (design decision 2)."""
    return f"key {key} is already {holder}'s; make keys unique per {field}, e.g. a key field that includes the {field}"


def _own_keys(store: Store, dataset: Dataset, records: Sequence[Record]) -> tuple[list[Record], list[SetAside]]:
    """For a dataset read from a table, the records whose key no other row holds, and the rest set aside.

    A key belongs to the row that holds it in record state, while that row is still in the table,
    else to the first row this read met it in; another row's record of it is never moved or merged (#94).
    """
    table = dataset.table
    if table is None:
        return list(records), []
    state = store.dataset_state(dataset.name)
    rows = {row.name for row in table.rows}
    holders: dict[str, object] = {}
    kept: list[Record] = []
    set_aside: list[SetAside] = []
    for record in records:
        key = record_key(record, dataset.key_field)
        old = state.get(key)
        held = json.loads(old.partition_key).get(table.field) if old is not None and old.present else None
        held = held if held in rows else None  # a row no longer in the table, or a slice before it, holds nothing
        holder = holders.setdefault(key, held if held is not None else record[table.field])
        if holder == record[table.field]:
            kept.append(record)
        else:
            set_aside.append(SetAside(key, key_held_elsewhere(key, holder, table.field)))
    return kept, set_aside


def transformed(change: SourceChange, transform: Callable[..., object], ctx: Context) -> SourceChange | str | None:
    """What one dataset transform makes of a change: a change, None for `Skip`, or why the record is set aside."""
    try:
        result = transform(change, ctx)
    except Exception as err:  # noqa: BLE001  # a transform's error sets its record aside (#31 point 9)
        return f"a dataset transform failed: {type(err).__name__}: {err}"
    if result is Skip:
        return None
    if isinstance(result, list | tuple):
        return "a dataset transform returned several records; only a route transform may split one"
    if not isinstance(result, SourceChange):
        return f"a dataset transform returned {result!r}, not a change or Skip"
    if result.key != change.key:
        return f"a dataset transform changed the key from {change.key} to {result.key}"
    return result


def _run_transforms(dataset: Dataset, records: Sequence[Record], ctx: Context) -> tuple[list[Record], list[SetAside]]:
    """Runs the dataset's transforms on each record, in order; `Skip` leaves a record out, an error sets it aside."""
    kept: list[Record] = []
    set_aside: list[SetAside] = []
    for record in records:
        change: SourceChange | None = SourceChange(record_key(record, dataset.key_field), record)
        for transform in dataset.transforms:
            outcome = transformed(change, transform, ctx)
            if isinstance(outcome, str):
                set_aside.append(SetAside(record_key(record, dataset.key_field), outcome))
            change = outcome if isinstance(outcome, SourceChange) else None
            if change is None:
                break
        if change is not None:
            kept.append(change.record)
    return kept, set_aside


def _routed(dataset: Dataset, records: Iterable[Record]) -> tuple[list[ReadRecord], list[SetAside]]:
    """Each record with its key and slice; one that lacks a field its slice comes from is set aside."""
    routed: list[ReadRecord] = []
    set_aside: list[SetAside] = []
    for record in records:
        key = record_key(record, dataset.key_field)
        try:
            partition = partition_of(dataset.scheme, record, key)
        except ValueError as err:
            set_aside.append(SetAside(key, str(err)))
            continue
        routed.append(ReadRecord(key, record, partition, values_key(partition.values)))
    return routed, set_aside


def read_dataset(store: Store, dataset: Dataset, readers: Readers, ctx: Context) -> ReadOutcome:
    """Reads the dataset and runs its transforms and shape check, keeping the open read when the read fails.

    `readers` gives the source each slice is read through, with its context; `ctx` is the transforms'.

    A crash (`Killed`) or an error of the source fails the read and keeps the open read, so the
    next run resumes it; a shape check that fails the version drops the open read.
    """
    try:
        open_read = _read_blocks(store, dataset, readers)
        checked_deletes = _check_missing(store, dataset, readers, open_read)
    except Killed:
        return ReadOutcome(failure="the read crashed; the next run resumes it from its last block")
    except Exception as err:  # noqa: BLE001  # any error of the source fails the read, with its traceback
        return ReadOutcome(failure=f"the read failed: {''.join(traceback.format_exception(err)).strip()}")
    del store.open_reads[dataset.name]
    keyed, set_aside = _keyed(open_read.records, dataset.key_field)
    owned, held_elsewhere = _own_keys(store, dataset, keyed)
    set_aside += held_elsewhere
    kept, transform_set_aside = _run_transforms(dataset, last_copies(owned, dataset.key_field), ctx)
    set_aside += transform_set_aside
    shape = dataset.declared_shape
    if shape is not None:
        verdict = check_records(shape, kept, dataset.key_field, fail_read=dataset.on_invalid == "fail_version")
        if verdict.failure is not None:
            return ReadOutcome(failure=f"the shape check failed the read: {verdict.failure}")
        kept = list(verdict.passing)
        set_aside += [SetAside(key, "; ".join(reasons)) for key, reasons in verdict.set_aside]
    routed, routing_set_aside = _routed(dataset, kept)
    return ReadOutcome(
        records=tuple(routed),
        deleted_keys=tuple(each.key for each in open_read.deletes),
        read_keys=frozenset(record_key(record, dataset.key_field) for record in keyed),
        set_aside=tuple(set_aside + routing_set_aside),
        complete=all(open_read.finished.values()),
        read_count=len(open_read.records),
        positions=tuple(open_read.cursors.items()),
        checked_deletes=tuple(checked_deletes),
    )
