"""Two versions of a slice compared, record by record and field by field (dashboard-pages, design decision 3; R7.6).

A version keeps its changes, not the whole slice, so the keys changed by any version after the
first and up to the second are gathered, a record that moved to another slice with them, and each
is read as it was at both (`snapshot`). A key that ends as it began is left out. Version 0 is the
slice before its first version. At most `MOST_VERSIONS` versions and `MOST_CHANGES` changes are
looked through, and `MOST_BLOCKS` blocks read for it all, counted before any is; past that, and
where the records of any version between the two are no longer kept, the page says why it can't
compare. Personal values are hidden (`masking`).
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from fcon_sdk.core.keys import record_key
from fcon_server.data.blocks import decode_records
from fcon_server.data.browsing import PAGE, DatasetHead, the_dataset, the_slice
from fcon_server.data.masking import Personal, personal_of
from fcon_server.data.snapshot import MOST_BLOCKS, SnapshotError, blocks_as_of, slice_records_as_of
from fcon_server.data.versions import Dataset, stored_blocks
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

type Change = Literal["added", "changed", "deleted"]

MOST_VERSIONS = 200
MOST_CHANGES = 20_000


class NoSuchVersionError(LookupError):
    """The slice has no version of this number."""

    def __init__(self, number: int) -> None:
        super().__init__(f"the slice has no version {number}")
        self.number = number


@dataclass(frozen=True)
class FieldDiff:
    """A field that differs, as it was at both versions; None where the record or the field was not there."""

    name: str
    before: str | None
    after: str | None


@dataclass(frozen=True)
class RecordDiff:
    """A record that differs between the two versions: its key, what happened to it, and each field that differs."""

    key: str
    change: Change
    fields: tuple[FieldDiff, ...]


@dataclass(frozen=True)
class Asked:
    """Which two versions are compared, the lower first; the key the page starts after, and the one kind of change shown."""

    first: int
    second: int
    after: str | None = None
    only: Change | None = None


@dataclass(frozen=True)
class Comparison:
    """What differs between the two versions of the slice: in all, and a page of the records by key.

    `problem` says why they can't be compared; nothing else is told then.
    """

    dataset: DatasetHead
    slice_id: UUID
    slice_name: str
    asked: Asked
    counts: Mapping[Change, int]
    records: tuple[RecordDiff, ...]
    next: str | None
    hidden: tuple[str, ...] = ()
    problem: str | None = None


@dataclass(frozen=True)
class _Commit:
    """The commit a version of the slice has."""

    commit_number: int


_COMMIT = """
    SELECT commit_number FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND partition_id = %(slice_id)s AND number = %(number)s
"""


def _commit_of(tx: Transaction, slice_id: UUID, number: int) -> int:
    """The commit of the slice's version `number`; 0 for version 0, before its first."""
    if number == 0:
        return 0
    found = tx.fetch_one(_Commit, _COMMIT, {"slice_id": slice_id, "number": number})
    if found is None:
        raise NoSuchVersionError(number)
    return found.commit_number


@dataclass(frozen=True)
class _Between:
    """A version between the two: the slice's own, or one that took records from it."""

    id: UUID
    is_own: bool
    is_kept: bool
    changes: int
    block_count: int


_BETWEEN = """
    SELECT id, partition_id = %(slice_id)s AS is_own, state = 'sealed' AS is_kept,
        added + changed + deleted AS changes, block_count
    FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
        AND commit_number > %(first)s AND commit_number <= %(second)s
        AND (partition_id = %(slice_id)s OR %(slice_id)s = ANY(moved_from_partition_ids))
    ORDER BY commit_number LIMIT %(limit)s
"""


class _CannotError(Exception):
    """The two versions can't be compared; the message says why, in the page's words."""


def _versions_between(tx: Transaction, dataset: Dataset, slice_id: UUID, first: int, second: int) -> list[_Between]:
    """The versions after commit `first`, up to `second`, once they are all kept and no more than a page looks through.

    One no longer kept would leave out what it changed, although both ends can still be read from a base.
    """
    params = {"slice_id": slice_id, "dataset_id": dataset.id, "first": first, "second": second}
    versions = tx.fetch_all(_Between, _BETWEEN, {**params, "limit": MOST_VERSIONS + 1})
    if len(versions) > MOST_VERSIONS or sum(each.changes for each in versions) > MOST_CHANGES:
        raise _CannotError(_TOO_FAR)
    if not all(each.is_kept for each in versions):
        raise _CannotError(f"{_NOT_KEPT}: a version between them has gone")
    blocks = sum(each.block_count for each in versions)
    if blocks + sum(blocks_as_of(tx, dataset, slice_id, each) for each in (first, second)) > MOST_BLOCKS:
        raise _CannotError(_TOO_MUCH)
    return versions


def _keys_of(tx: Transaction, dataset: Dataset, slice_id: UUID, versions: Sequence[_Between]) -> set[str]:
    """The keys any of the versions changed in the slice or took from it."""
    keys: set[str] = set()
    for version in versions:
        for block in stored_blocks(tx, [version.id]):
            if block.kind != "records":
                continue
            left_out = set(block.left_out_rows)
            keys.update(
                record_key(record.fields, dataset.key_field)
                for row, record in enumerate(decode_records(block.data))
                if row not in left_out and (version.is_own or record.moved_from == slice_id)
            )
    return keys


def _diff(
    personal: Personal, key: str, before: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> RecordDiff:
    """What differs of one record, a hidden field only said to differ."""
    change: Change = "added" if before is None else "deleted" if after is None else "changed"
    old, new = before or {}, after or {}

    def side(record: Mapping[str, Any], name: str) -> str | None:
        """One side's value as it is shown."""
        return None if record.get(name) is None else personal.text(name, record[name])

    names = sorted({name for name in {*old, *new} if old.get(name) != new.get(name)})
    return RecordDiff(key, change, tuple(FieldDiff(name, side(old, name), side(new, name)) for name in names))


def _differences(tx: Transaction, dataset: Dataset, slice_id: UUID, asked: Asked) -> list[RecordDiff]:
    """Every record that differs between the two versions, by key."""
    first, second = (_commit_of(tx, slice_id, number) for number in (asked.first, asked.second))
    keys = _keys_of(tx, dataset, slice_id, _versions_between(tx, dataset, slice_id, first, second))
    old = slice_records_as_of(tx, dataset, slice_id, keys, first)
    new = slice_records_as_of(tx, dataset, slice_id, keys, second)
    personal = personal_of(tx, dataset.id, dataset.key_field)
    return [_diff(personal, key, old.get(key), new.get(key)) for key in sorted(keys) if old.get(key) != new.get(key)]


_TOO_FAR = (
    f"there are more than {MOST_VERSIONS} versions or {MOST_CHANGES:,} changes between them: choose two versions nearer"
    " to each other"
)
_TOO_MUCH = f"more than {MOST_BLOCKS} blocks of stored records would have to be read for it"
_NOT_KEPT = "some of their records are no longer kept"


def compare(store: Store, caller: Caller, name: str, slice_id: UUID, asked: Asked) -> Comparison:
    """What differs between two versions of the dataset's slice; for anyone who may see stored data.

    Raises `NotFoundError` for a dataset or slice the caller's tenant has not, and
    `NoSuchVersionError` for a number that is no version of the slice.
    """
    require(store, caller, Action.SEE_STORED_DATA)
    problem, found = None, list[RecordDiff]()
    with store.transaction(caller.context) as tx:
        dataset, head = the_dataset(tx, name)
        _, slice_name = the_slice(tx, dataset, slice_id)
        personal = personal_of(tx, dataset.id, dataset.key_field)
        try:
            found = _differences(tx, dataset, slice_id, asked)
        except _CannotError as refusal:
            problem = str(refusal)
        except SnapshotError as refusal:  # its text names the slice
            problem = _NOT_KEPT if personal.hides_in_names(dataset.scheme) else f"{_NOT_KEPT}: {refusal}"
    counts = Counter[Change](each.change for each in found)
    wanted = [each for each in found if asked.only in (None, each.change) and each.key > (asked.after or "")]
    shown = tuple(wanted[:PAGE])
    hidden = tuple(sorted({each.name for record in shown for each in record.fields if personal.hides(each.name)}))
    after = shown[-1].key if len(wanted) > PAGE else None
    return Comparison(head, slice_id, slice_name, asked, counts, shown, after, hidden, problem)
