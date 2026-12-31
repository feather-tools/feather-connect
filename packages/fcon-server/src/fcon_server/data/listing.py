"""What the `fcon data` commands show of a dataset now: its slices' versions, a version's records, one record.

Stored-versions design decision 12. Plain functions over the store, for the command line (and the
data pages to come) to print. Content as of an earlier commit is the snapshot's (`snapshot`);
here a record's content is the one the version that last changed it holds.
"""

from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import UUID

from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import business_name
from fcon_server.data import lookups
from fcon_server.data.blocks import BlockRecord, decode_records
from fcon_server.data.lookups import LookedUp
from fcon_server.data.partitions import Partition
from fcon_server.data.snapshot import marking_lost, whole_or_lost
from fcon_server.data.versions import Counts, Dataset, VersionKind, VersionState
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

type Change = Literal["added", "changed", "deleted"]


@dataclass(frozen=True)
class VersionShown:
    """One stored version of a slice: its number, commit, kind, state and counts, and what its read looked up."""

    id: UUID
    number: int
    commit_number: int
    kind: VersionKind
    state: VersionState
    counts: Counts
    lookups: list[LookedUp] = field(default_factory=list[LookedUp])


@dataclass(frozen=True)
class SliceShown:
    """One slice of a dataset by its business name, with its stored versions in number order."""

    name: str
    partition_id: UUID
    versions: list[VersionShown] = field(default_factory=list[VersionShown])


@dataclass(frozen=True)
class VersionRecord:
    """One record of a version: its key and whether the version added, changed or deleted it."""

    key: str
    change: Change


@dataclass(frozen=True)
class RecordNow:
    """A record as record state has it now, with the content of the version that last changed it."""

    key: str
    slice_name: str
    version_number: int
    commit_number: int
    is_present: bool
    fields: dict[str, Any]


@dataclass(frozen=True)
class _VersionRow:
    """A stored version's row, with its slice."""

    id: UUID
    partition_id: UUID
    read_id: UUID
    number: int
    commit_number: int
    kind: VersionKind
    state: VersionState
    records_read: int
    added: int
    changed: int
    deleted: int
    unchanged: int


_PARTITIONS = """
    SELECT id, dataset_id, "values", values_key, starts_at, ends_at, labels, last_version_number, row_version
    FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
    ORDER BY starts_at NULLS FIRST, values_key
"""
_VERSIONS = """
    SELECT id, partition_id, read_id, number, commit_number, kind, state, records_read, added, changed, deleted,
        unchanged
    FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND state IN ('sealed', 'lost', 'expired')
    ORDER BY number
"""


def _name(dataset: Dataset, partition: Partition) -> str:
    """The slice's business name."""
    return business_name(dataset.scheme, partition.values, partition.labels)


def slices_with_versions(store: Store, context: Context, dataset: Dataset) -> list[SliceShown]:
    """Every slice of the dataset, in time order, each with its stored versions; an open read is none.

    A version shows what its read's transforms looked up, pinned at the read's first lookup of each
    dataset (route-transforms, decision 4).
    """
    with store.transaction(context) as tx:
        found = tx.fetch_all(Partition, _PARTITIONS, {"dataset_id": dataset.id})
        rows = tx.fetch_all(_VersionRow, _VERSIONS, {"dataset_id": dataset.id})
        pins = lookups.looked_up(tx, "read_id", list({row.read_id for row in rows}))
    slices = {partition.id: SliceShown(_name(dataset, partition), partition.id) for partition in found}
    for row in rows:
        counts = Counts(row.records_read, row.added, row.changed, row.deleted, row.unchanged)
        looked_up = pins.get(row.read_id, [])
        shown = VersionShown(row.id, row.number, row.commit_number, row.kind, row.state, counts, looked_up)
        slices[row.partition_id].versions.append(shown)
    return list(slices.values())


@dataclass(frozen=True)
class _Block:
    """A records block of a version, with the rows sealing left out or found added."""

    left_out_rows: list[int]
    added_rows: list[int]
    data: bytes


_BLOCKS = """
    SELECT left_out_rows, added_rows, data FROM fcon.record_block
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND kind = 'records' ORDER BY number
"""


def _changes(tx: Transaction, version_id: UUID) -> list[tuple[BlockRecord, Change]]:
    """The version's records that are changes, in the order it holds them, each with its change.

    Raises the snapshot's `VersionLostError` for a version whose stored blocks are gone, marked lost.
    """
    whole_or_lost(tx, version_id)
    changes: list[tuple[BlockRecord, Change]] = []
    for block in tx.fetch_all(_Block, _BLOCKS, {"version_id": version_id}):
        left_out, added = set(block.left_out_rows), set(block.added_rows)
        for index, record in enumerate(decode_records(block.data)):
            if index in left_out:
                continue
            change: Change = "deleted" if record.is_deleted else "added" if index in added else "changed"
            changes.append((record, change))
    return changes


def version_records(store: Store, context: Context, dataset: Dataset, version_id: UUID) -> list[VersionRecord]:
    """The keys the version added, changed or deleted, in the order it holds them; raises as `_changes` does."""
    with marking_lost(store, context), store.transaction(context) as tx:
        changes = _changes(tx, version_id)
    return [VersionRecord(record_key(record.fields, dataset.key_field), change) for record, change in changes]


@dataclass(frozen=True)
class _StateRow:
    """A record's state, with the version that last changed it."""

    partition_id: UUID
    is_present: bool
    changed_version_id: UUID
    number: int
    commit_number: int


_STATE = """
    SELECT s.partition_id, s.is_present, s.changed_version_id, v.number, v.commit_number
    FROM fcon.record_state s
    JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.changed_version_id
    WHERE s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s AND s.key = %(key)s
"""
_PARTITION = """
    SELECT id, dataset_id, "values", values_key, starts_at, ends_at, labels, last_version_number, row_version
    FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def record_now(store: Store, context: Context, dataset: Dataset, key: str) -> RecordNow | None:
    """The record of this key as it is now: its slice, last change, whether it is at the source, its content.

    None when the dataset never had the key. A removed record's content is its delete record's: the key.
    Raises as `_changes` does for the version that last changed it.
    """
    with marking_lost(store, context), store.transaction(context) as tx:
        state = tx.fetch_one(_StateRow, _STATE, {"dataset_id": dataset.id, "key": key})
        if state is None:
            return None
        partition = tx.fetch_one(Partition, _PARTITION, {"id": state.partition_id})
        changes = _changes(tx, state.changed_version_id)
    if partition is None:  # pragma: no cover - record state's partition has a foreign key
        raise LookupError(state.partition_id)
    held = [record.fields for record, _ in changes if record_key(record.fields, dataset.key_field) == key]
    return RecordNow(key, _name(dataset, partition), state.number, state.commit_number, state.is_present, held[-1])
