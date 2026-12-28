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
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from fcon_sdk.change_detection import Full
from fcon_sdk.changes import Block, Record, SourceChange
from fcon_sdk.connectors import Context, Source, implements
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.order import last_answers, last_copies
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

    `checked_deletes` are the stored keys a `Full()` read lacked that its source said are gone
    when asked. `positions` are where each slice's read got to, moved at sealing. `failure` says
    why the read failed; then nothing is sealed.
    """

    records: tuple[ReadRecord, ...] = ()
    deleted_keys: tuple[str, ...] = ()
    set_aside: tuple[SetAside, ...] = ()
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


class _Refused(Exception):  # a refusal, said to the run as its failure
    """A block the engine refuses, as a worker does: the read fails with the reason."""


def _check_reported(dataset: Dataset, deletes: Sequence[Deleted]) -> None:
    """Refuses deletes a block reports in a dataset split in slices, where one could remove another slice's record.

    A worker refuses them too (`fcon_server.hosting.session`); a delete its check finds by asking
    the source by key is not reported, and goes on.
    """
    if deletes and dataset.scheme.fields:
        raise _Refused(
            "the source reported deletes in a dataset split in slices, where one could remove another slice's "
            "record: read the dataset in one slice, or leave the deletes out"
        )


def _deletes_read(store: Store, dataset: Dataset, open_read: OpenRead, block: Block) -> int:
    """How many of a block's deletes a worker counts as records read: those of a record held or read."""
    if not block.deletes:
        return 0
    known = {key for key, state in store.dataset_state(dataset.name).items() if state.present}
    known |= {str(record.get(dataset.key_field)) for record in open_read.records}
    return sum(1 for each in block.deletes if each.key in known)


def _note_replaced(open_read: OpenRead, records: Sequence[Record], key_field: str) -> None:
    """Notes, with its slice, the copy an earlier block gave of each key a block gives again: a worker counted it in its block."""
    again = {str(record.get(key_field)) for record in records} & open_read.slice_of.keys()
    if again:
        earlier = {key: record for record in open_read.records if (key := str(record.get(key_field))) in again}
        open_read.replaced += [(open_read.slice_of[key], record) for key, record in earlier.items()]


def _read_blocks(store: Store, dataset: Dataset, readers: Readers) -> OpenRead:
    """Reads every slice not finished yet into the dataset's open read, resuming each from its cursor.

    Notes the slice that listed each key, and the deletes each slice reported that count as read
    (`_deletes_read`). Raises what the source raises, and `_Refused`; the open read keeps what its
    blocks gave until then.
    """
    open_read = store.open_reads.setdefault(dataset.name, OpenRead())
    for slice_key, partition in _slices(dataset, readers):
        if slice_key in open_read.finished:
            continue
        start = None if isinstance(dataset.change, Full) else store.positions.get((dataset.name, slice_key))
        saw_last = False
        source, ctx = readers(partition)
        for block in source.read(ctx, open_read.cursors.get(slice_key, start), partition):
            _check_reported(dataset, block.deletes)
            deleted = _deletes_read(store, dataset, open_read, block)
            open_read.deleted[slice_key] = open_read.deleted.get(slice_key, 0) + deleted
            _note_replaced(open_read, block.records, dataset.key_field)
            open_read.slice_of |= {str(record.get(dataset.key_field)): slice_key for record in block.records}
            _keep(open_read, _owned(dataset, partition, block.records), block.deletes, dataset.key_field)
            if block.cursor is not None:  # a block without a cursor leaves where the read got to
                open_read.cursors[slice_key] = block.cursor
            if block.last:
                saw_last = True
                break
        open_read.finished[slice_key] = saw_last
    return open_read


def _is_checked(dataset: Dataset, open_read: OpenRead) -> bool:
    """Whether the read is a complete `Full()` read, every slice's list ended: what it lacked is checked."""
    return isinstance(dataset.change, Full) and bool(open_read.finished) and all(open_read.finished.values())


def _ended_early(dataset: Dataset, open_read: OpenRead) -> str | None:
    """Why a `Full()` read is refused whose source ended a slice's read before its last block; None when none did.

    As a worker refuses it: what such a read gives, deletes it reports included, is never sealed.
    """
    if isinstance(dataset.change, Full) and not all(open_read.finished.values()):
        return "the read failed: its source said a complete read was done before its last block"
    return None


def _held_by_slice(store: Store, dataset: Dataset, slices: dict[str, Partition | None]) -> dict[str, list[str]]:
    """The present stored keys of each slice the read reads, by its slice key."""
    held: dict[str, list[str]] = {}
    for key, state in store.dataset_state(dataset.name).items():
        slice_key = WHOLE if WHOLE in slices else state.partition_key
        if state.present and slice_key in slices:
            held.setdefault(slice_key, []).append(key)
    return held


def _slice_key(dataset: Dataset, open_read: OpenRead, record: Record) -> str:
    """The slice key of the slice a passing record was listed in: its row's for a table, else the last to list its key."""
    if (table := dataset.table) is not None:
        return values_key({table.field: record[table.field]})
    return open_read.slice_of[str(record.get(dataset.key_field))]


def _empty_slice(
    store: Store, dataset: Dataset, open_read: OpenRead, passing: Sequence[Record], ctx: Context
) -> str | None:
    """Why a complete `Full()` read is refused: a slice whose list gave no record that passes (R3.9).

    None when the dataset allows an empty slice, or every slice's list gave a record that passed
    the transforms and shape check, or a delete counted as read (`_deletes_read`), as a worker
    counts them (review 5, level 2.1). A worker counts each block's records, so a passing copy a
    later block gave again counts for its slice too, though the later copy wins (check of round 5,
    level 2.1); such a copy goes through the checks only here, when its slice has nothing else. Checked per slice before anything is fetched, as a worker
    does, so another slice's records, or a fetch, never make an empty list look less empty.
    """
    if dataset.allow_empty or not _is_checked(dataset, open_read):
        return None
    passed = Counter(_slice_key(dataset, open_read, record) for record in passing)
    for slice_key in open_read.finished:
        if passed[slice_key] or open_read.deleted.get(slice_key):
            continue
        replaced = (record for key, record in open_read.replaced if key == slice_key)
        if not any(_checked(store, dataset, [record], ctx).passing for record in replaced):
            where = "" if slice_key == WHOLE else f" of slice {slice_key}"
            return f"the complete read found no records{where}; give the dataset allow_empty=True when a read may find none"
    return None


def _replaced_failure(store: Store, dataset: Dataset, open_read: OpenRead, ctx: Context) -> str | None:
    """Why a copy a later block gave again fails the version, as a worker fails it in its own block; None when none does.

    A worker checks each block's copy as it crosses, so a copy failing the shape check fails the
    version though a later copy of its key would pass (Codex round 6, level 2).
    """
    if dataset.on_invalid != "fail_version":
        return None
    failures = (_checked(store, dataset, [record], ctx).failure for _, record in open_read.replaced)
    return next((failure for failure in failures if failure is not None), None)


def _check_missing(
    store: Store, dataset: Dataset, readers: Readers, open_read: OpenRead
) -> tuple[list[str], list[Record]]:
    """Asks the source for each stored record a complete `Full()` read lacked; gives the keys it said are gone, and those it found.

    The records it found are each set to its row for a table's slice.
    Each key's last answer counts, as on a worker (`last_answers`). A key of a slice this read did
    not read, or whose source can't fetch, is left as it is; one a block said is deleted is not
    missing: that is the source's own word, as on a worker.
    """
    if not _is_checked(dataset, open_read):
        return [], []
    read = {str(record.get(dataset.key_field)) for record in open_read.records} | {
        each.key for each in open_read.deletes
    }
    slices = dict(_slices(dataset, readers))
    lacked = {
        slice_key: [key for key in keys if key not in read]
        for slice_key, keys in _held_by_slice(store, dataset, slices).items()
    }
    gone: list[str] = []
    found: list[Record] = []
    for slice_key, keys in lacked.items():
        source, ctx = readers(slices[slice_key])
        if not keys or not implements(source, "fetch"):
            continue
        answers = last_answers(source.fetch(ctx, keys), dataset.key_field)
        given = [record for key, record in answers.items() if record is not None and key in keys]
        found += _owned(dataset, slices[slice_key], given)
        gone += [key for key, record in answers.items() if record is None and key in keys]
    return gone, found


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


@dataclass(frozen=True)
class _Checked:
    """Records after a worker's checks: those that pass, those set aside, and why the read fails, if it does."""

    passing: list[Record]
    set_aside: list[SetAside]
    failure: str | None = None


def _checked(store: Store, dataset: Dataset, records: Sequence[Record], ctx: Context) -> _Checked:
    """The last copy of each key through the checks a worker's records pass: key, row, transforms, shape."""
    keyed, set_aside = _keyed(records, dataset.key_field)
    owned, held_elsewhere = _own_keys(store, dataset, keyed)
    kept, transform_set_aside = _run_transforms(dataset, last_copies(owned, dataset.key_field), ctx)
    set_aside += held_elsewhere + transform_set_aside
    shape = dataset.declared_shape
    if shape is None:
        return _Checked(kept, set_aside)
    verdict = check_records(shape, kept, dataset.key_field, fail_read=dataset.on_invalid == "fail_version")
    if verdict.failure is not None:
        return _Checked([], set_aside, f"the shape check failed the read: {verdict.failure}")
    return _Checked(
        list(verdict.passing), set_aside + [SetAside(key, "; ".join(why)) for key, why in verdict.set_aside]
    )


def _failure(err: BaseException) -> str:
    """Why a read failed on a crash (`Killed`), a refused block, or an error of the source, with its traceback."""
    if isinstance(err, Killed):
        return "the read crashed; the next run resumes it from its last block"
    if isinstance(err, _Refused):
        return f"the read failed: {err}"
    return f"the read failed: {''.join(traceback.format_exception(err)).strip()}"


def read_dataset(store: Store, dataset: Dataset, readers: Readers, ctx: Context) -> ReadOutcome:
    """Reads the dataset and runs its transforms and shape check, keeping the open read when the read fails.

    `readers` gives the source each slice is read through, with its context; `ctx` is the transforms'.

    A crash (`Killed`) or an error of the source fails the read and keeps the open read, so the
    next run resumes it; so does a block it refuses (`_check_reported`). A shape check that fails
    the version, a `Full()` read whose source ended before its last block (`_ended_early`), or an
    empty list of a slice that holds records (`_empty_slice`), drops the open read. The list's
    records go through the checks before what it lacked is fetched, the fetched ones after: each
    record once.
    """
    try:
        open_read = _read_blocks(store, dataset, readers)
    except (Killed, Exception) as err:  # noqa: BLE001  # any error of the source fails the read
        return ReadOutcome(failure=_failure(err))
    refused = _ended_early(dataset, open_read)
    listed = _Checked([], []) if refused else _checked(store, dataset, open_read.records, ctx)
    refused = refused or _replaced_failure(store, dataset, open_read, ctx) or listed.failure
    refused = refused or _empty_slice(store, dataset, open_read, listed.passing, ctx)
    if refused:
        del store.open_reads[dataset.name]
        return ReadOutcome(failure=refused)
    try:
        checked_deletes, found = _check_missing(store, dataset, readers, open_read)
    except (Killed, Exception) as err:  # noqa: BLE001  # any error of the source fails the read
        return ReadOutcome(failure=_failure(err))
    del store.open_reads[dataset.name]
    fetched = _checked(store, dataset, found, ctx)
    if fetched.failure is not None:
        return ReadOutcome(failure=fetched.failure)
    routed, routing_set_aside = _routed(dataset, listed.passing + fetched.passing)
    return ReadOutcome(
        records=tuple(routed),
        deleted_keys=tuple(each.key for each in open_read.deletes),
        set_aside=tuple(listed.set_aside + fetched.set_aside + routing_set_aside),
        read_count=len(open_read.records) + len(found),
        positions=tuple(open_read.cursors.items()),
        checked_deletes=tuple(checked_deletes),
    )
