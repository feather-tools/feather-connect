"""What a change is shown with: the source's record it was made of, and what its route's review names (approvals).

A version's record is read from its block; one of a slice's state from the slice as of its commit.
What the retention has deleted, or a block this version can't read, is `Missing.NOT_KNOWN`, and a state
of too many blocks to read for a page `Missing.TOO_MUCH`, never an error: a hold's page still shows what
would be sent. For an approver who may see personal data only;
the caller checks.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from fcon_sdk.core.keys import record_key
from fcon_sdk.review import Review, read_review
from fcon_server.data.blocks import BlockFormatError, BlockRecord, decode_records
from fcon_server.data.snapshot import MOST_BLOCKS, SnapshotError, blocks_as_of, slice_records_as_of
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.routes import dataset_of
from fcon_server.delivery.seen import Missing, Side
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class SliceOf:
    """The slice the changes are of: its dataset and its partition."""

    dataset_id: UUID
    partition_id: UUID


@dataclass(frozen=True)
class _Block:
    """A block of a version's records as it is stored."""

    version_id: UUID
    number: int
    data: bytes = field(repr=False)


_BLOCKS = """
    SELECT b.version_id, b.number, b.data FROM fcon.record_block b
    JOIN unnest(%(versions)s::uuid[], %(numbers)s::integer[]) AS wanted (version_id, number)
        ON b.version_id = wanted.version_id AND b.number = wanted.number
    WHERE b.tenant_id = %(tenant_id)s AND b.kind = 'records'
"""


type _Rows = Mapping[tuple[UUID | None, int], list[BlockRecord]]


def sources_of(tx: Transaction, of: SliceOf, changes: Sequence[KeptChange]) -> list[Side]:
    """The source's record of each change, in their order; what is `Missing` said for one there is none of.

    A change of a slice's state says its place in the state's blocks, not in its version's, so a row of
    another key than the change's is not taken: the slice is then read as of the change's commit.
    """
    key_field = dataset_of(tx, of.dataset_id).key_field
    rows = _rows(tx, {(each.version_id, each.block_number) for each in changes if each.version_id is not None})
    found = [Missing.NOT_THERE if each.role == "removed" else _in_block(rows, each, key_field) for each in changes]
    by_commit: dict[int, set[str]] = {}
    for change, side in zip(changes, found, strict=True):
        if side is None:
            by_commit.setdefault(change.commit_number, set()).add(change.key)
    states = _states(tx, of, by_commit)
    return [
        states[change.commit_number].get(change.key, Missing.NOT_KNOWN) if side is None else side
        for change, side in zip(changes, found, strict=True)
    ]


def _in_block(rows: _Rows, change: KeptChange, key_field: str) -> Side | None:
    """The record of the version's row the change names, or None when that row is not there or is another record's."""
    block = rows.get((change.version_id, change.block_number), [])
    if change.row_index >= len(block):
        return None
    record = block[change.row_index]
    if record.fields.get(key_field) is None or record_key(record.fields, key_field) != change.key:
        return None
    return Missing.NOT_THERE if record.is_deleted else _without_nulls(record.fields)


def _without_nulls(fields: Mapping[str, object]) -> Side:
    """A block's record without the nulls the block gives a field the record lacks."""
    return {name: value for name, value in fields.items() if value is not None}


def _rows(tx: Transaction, wanted: set[tuple[UUID, int]]) -> _Rows:
    """The records of each of the versions' blocks that is still kept and can be read."""
    versions, numbers = [version for version, _ in wanted], [number for _, number in wanted]
    found: dict[tuple[UUID | None, int], list[BlockRecord]] = {}
    for block in tx.fetch_all(_Block, _BLOCKS, {"versions": versions, "numbers": numbers}):
        try:
            found[block.version_id, block.number] = decode_records(block.data)
        except BlockFormatError:
            continue
    return found


def _states(tx: Transaction, of: SliceOf, by_commit: Mapping[int, set[str]]) -> dict[int, dict[str, Side]]:
    """The slice's records of the keys as of each commit, the newest first while no more than `MOST_BLOCKS` are read."""
    states: dict[int, dict[str, Side]] = {}
    left = MOST_BLOCKS
    for commit in sorted(by_commit, reverse=True):
        left -= blocks_as_of(tx, dataset_of(tx, of.dataset_id), of.partition_id, commit)
        keys = by_commit[commit]
        states[commit] = _state(tx, of, commit, keys) if left >= 0 else dict.fromkeys(keys, Missing.TOO_MUCH)
    return states


def _state(tx: Transaction, of: SliceOf, commit_number: int, keys: set[str]) -> dict[str, Side]:
    """The slice's records of these keys as of the commit, by key; a key it had none of, or when it can't be read, is told so."""
    try:
        held = slice_records_as_of(tx, dataset_of(tx, of.dataset_id), of.partition_id, keys, commit_number)
    except SnapshotError, BlockFormatError:
        return {}
    return {key: held.get(key, Missing.NOT_THERE) for key in keys}


@dataclass(frozen=True)
class _Review:
    """What a route's definition says its changes are shown by."""

    review: Any


_REVIEW = """
    SELECT d.definition -> 'review' AS review FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d ON d.tenant_id = %(tenant_id)s
        AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND e.id = %(route_id)s
"""


def review_of(tx: Transaction, route_id: UUID | None) -> Review | None:
    """What the route's changes are shown by, as its newest definition says; None when it says nothing."""
    found = None if route_id is None else tx.fetch_one(_Review, _REVIEW, {"route_id": route_id})
    return None if found is None else read_review(found.review)
