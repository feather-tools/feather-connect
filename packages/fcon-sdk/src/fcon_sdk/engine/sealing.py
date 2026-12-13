"""Sealing a read: comparing it with record state, deciding deletes, and writing a version per slice (#31 points 4, 5 and 8).

Each record's fingerprint (`fcon_sdk.core.fingerprints`, over the shape's fields less the
dataset's exclusions) is compared with its key's record state: a new or returning key is added,
a different fingerprint or a different slice is changed (a record that moved slices is one
change, in its new slice, and its old slice gets a version too, so a route that replaces slices
whole drops it there, R3.10), the rest unchanged and left out (R3.8). Deletes are the keys the
source said are gone, and, after a complete `Full()` read, the keys it no longer found; those
above the dataset's cap are held for approval (#49 round 3). Then each slice with changes gets a
version, its changes cut into blocks that never change, and the position moves, all at once.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from fcon_sdk.change_detection import Full
from fcon_sdk.core.fingerprints import record_fingerprint
from fcon_sdk.core.shape import fingerprinted_fields
from fcon_sdk.declarations import Dataset
from fcon_sdk.engine.reading import ReadOutcome
from fcon_sdk.engine.results import Hold
from fcon_sdk.engine.store import Entry, KeyState, Store, Version
from fcon_sdk.values import Partition


@dataclass
class SealOutcome:
    """What sealing made: the new versions, the counts it found, the deletes it held, or why it failed."""

    versions: list[Version] = field(default_factory=list[Version])
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    deleted: int = 0
    held: list[Hold] = field(default_factory=list[Hold])
    failure: str | None = None


@dataclass
class _Draft:
    """The changes found so far, by slice key, with each slice's partition and each key's new state."""

    changes: dict[str, list[Entry]] = field(default_factory=dict[str, list[Entry]])
    partitions: dict[str, Partition] = field(default_factory=dict[str, Partition])
    states: dict[str, KeyState] = field(default_factory=dict[str, KeyState])

    def add(self, entry: Entry, partition: Partition, partition_key: str, state: KeyState) -> None:
        """Adds one change to its slice, and the key's state once sealed."""
        self.changes.setdefault(partition_key, []).append(entry)
        self.partitions[partition_key] = partition
        self.states[entry.key] = state

    def vacate(self, partition: Partition, partition_key: str) -> None:
        """Gives a slice a record left a version, even with no change of its own, so its complete version drops it."""
        self.changes.setdefault(partition_key, [])
        self.partitions[partition_key] = partition


def _compare(store: Store, dataset: Dataset, read: ReadOutcome, outcome: SealOutcome) -> _Draft:
    """The upserts of the read's records that are new or changed; counts the unchanged ones."""
    state = store.dataset_state(dataset.name)
    fields = fingerprinted_fields(dataset.declared_shape, dataset.fingerprint_exclude)
    draft = _Draft()
    for each in read.records:
        fingerprint = record_fingerprint(each.record, fields, dataset.fingerprint_exclude)
        old = state.get(each.key)
        if old and old.present and old.fingerprint == fingerprint and old.partition_key == each.partition_key:
            outcome.unchanged += 1
            continue
        if old and old.present:
            outcome.changed += 1
            if old.partition_key != each.partition_key:
                draft.vacate(store.partitions[(dataset.name, old.partition_key)], old.partition_key)
        else:
            outcome.added += 1
        new_state = KeyState(fingerprint, each.partition_key, present=True, version_id="")
        draft.add(Entry("upsert", each.key, each.record), each.partition, each.partition_key, new_state)
    return draft


def _missing_keys(store: Store, dataset: Dataset, read: ReadOutcome) -> list[str]:
    """The stored keys a complete `Full()` read no longer found, in the order they were stored."""
    if not (isinstance(dataset.change, Full) and read.complete):
        return []
    state = store.dataset_state(dataset.name)
    return [key for key, each in state.items() if each.present and key not in read.read_keys]


def _held(dataset: Dataset, missing: Sequence[str], present: int) -> list[Hold]:
    """The `Full()` deletes held for approval: all of them when they are more than the cap's share of the stored records."""
    cap = dataset.change.delete_cap if isinstance(dataset.change, Full) else 1.0
    if not missing or len(missing) <= cap * present:
        return []
    reason = f"{len(missing)} of {present} stored records would be deleted, more than the cap of {cap:.0%}"
    return [Hold(key, "delete", reason) for key in missing]


def _add_deletes(store: Store, dataset: Dataset, keys: Sequence[str], draft: _Draft) -> int:
    """Adds a delete for each key the source still had, in its stored slice, with its last stored content; gives how many."""
    state = store.dataset_state(dataset.name)
    snapshot = store.snapshot.get(dataset.name, {})
    deleted = 0
    for key in dict.fromkeys(keys):
        old = state.get(key)
        if old is None or not old.present or key in draft.states:
            continue
        partition = store.partitions[(dataset.name, old.partition_key)]
        gone = KeyState(old.fingerprint, old.partition_key, present=False, version_id="")
        draft.add(Entry("delete", key, snapshot.get(key)), partition, old.partition_key, gone)
        deleted += 1
    return deleted


def _write_versions(store: Store, dataset: Dataset, draft: _Draft, block_size: int) -> list[Version]:
    """Seals a version per slice with changes, and updates record state, the snapshot and the slices' partitions."""
    versions: list[Version] = []
    stored = store.versions.setdefault(dataset.name, [])
    snapshot = store.snapshot.setdefault(dataset.name, {})
    for partition_key, entries in draft.changes.items():
        number = 1 + sum(1 for each in stored if each.partition_key == partition_key)
        blocks = tuple(tuple(entries[at : at + block_size]) for at in range(0, len(entries), block_size))
        version = Version(
            store.new_id("version"),
            store.tenant,
            dataset.name,
            draft.partitions[partition_key],
            partition_key,
            number,
            blocks,
        )
        store.partitions[(dataset.name, partition_key)] = version.partition
        for entry in entries:
            state = draft.states[entry.key]
            state.version_id = version.id
            store.dataset_state(dataset.name)[entry.key] = state
            if entry.op == "upsert" and entry.record is not None:
                snapshot[entry.key] = entry.record
            else:  # a delete carries the content it takes away
                snapshot.pop(entry.key, None)
        stored.append(version)
        versions.append(version)
    return versions


def seal(store: Store, dataset: Dataset, read: ReadOutcome, block_size: int) -> SealOutcome:
    """Compares the read with record state and seals a version per slice with changes; moves the position.

    Fails, sealing nothing, when a complete `Full()` read found no record of a dataset that has
    some, unless the dataset allows an empty slice (R3.9).
    """
    present = sum(1 for each in store.dataset_state(dataset.name).values() if each.present)
    if (
        isinstance(dataset.change, Full)
        and read.complete
        and read.read_count == 0
        and present
        and not dataset.allow_empty
    ):
        return SealOutcome(
            failure=f"the complete read found no records, and the dataset has {present}; "
            "give the dataset allow_empty=True when a read may find none"
        )
    outcome = SealOutcome()
    draft = _compare(store, dataset, read, outcome)
    missing = _missing_keys(store, dataset, read)
    outcome.held = _held(dataset, missing, present)
    held = {each.key for each in outcome.held}
    deletes = [*read.deleted_keys, *(key for key in missing if key not in held)]
    outcome.deleted = _add_deletes(store, dataset, deletes, draft)
    outcome.versions = _write_versions(store, dataset, draft, block_size)
    if not isinstance(dataset.change, Full):
        for slice_key, position in read.positions:
            store.positions[(dataset.name, slice_key)] = position
    return outcome
