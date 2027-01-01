"""Reading records into a dataset: an open version per slice, its blocks written as the records come.

Stored-versions design decisions 1, 5 and 6a; newest-version-wins, decisions 1 and 5 (ADRs 0053,
0054). `start_read` opens a read of a way (`Way`): for a complete read, an open version of each
slice it covers, which is the slice's read lock for that way (a second open read of the way is
refused, naming the open version), and draws the ticket of its first question (`Read.ask`). A
command's read whose lease ran out is cleaned up by the next read of its way, and the command,
should it come back, stops (`SliceTakenOverError`); a task's read is freed only by what happens to
its task. Leases are written from the database's clock. `Read.add` takes records as dicts, block by block, each block
in its own short transaction with the read cursor and a renewed lease: each record's fingerprint
and slice, the read-time look-up of the block's keys in record state (by dataset and key only:
a filter on the slice too made the planner pick the wrong index), and the candidates, the
records that differ from their state, written as a `records` block; a complete read also writes
a `keys` block of every key read. A record of a slice the read has no version of yet opens a
changes-only version there. `Read.seal` seals the read (`sealing`); a changes-only read seals by
itself every `seal_every` candidates, and a task's read opens its slice's next version in the same
transaction, so it holds the slice to its last seal. A read task waiting for its budget keeps its read (`park_read`), with no lease, and
its next claim resumes it from its cursor (`resume_parked`; call-budgets, design decision 6).
"""

from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
from typing import Any, Protocol, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.boundary.blocks import latest
from fcon_sdk.core.fingerprints import record_fingerprint
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import Values, business_name, slice_of, values_key
from fcon_sdk.values import JsonValue
from fcon_server.data import lookups, sealing
from fcon_server.data.blocks import BlockRecord, decode_fingerprints, encode_keys, encode_records
from fcon_server.data.missing import missing_keys
from fcon_server.data.partitions import Partition, ensure_partition
from fcon_server.data.versions import (
    VERSION_COLUMNS,
    Dataset,
    NewBlock,
    OtherWayInProgressError,
    ReadInProgressError,
    SliceTakenOverError,
    VersionKind,
    VersionRow,
    Way,
    draw_ticket,
    move_state,
    open_versions,
    partitions,
    remove_blocks,
    stored_blocks,
    write_blocks,
)
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import VERSION
from fcon_server.store.transaction import Store, Transaction

BLOCK_SIZE = 5_000  # records per block: the speed prototype's (design § The speed prototype)
LEASE_S = 300  # how long a read's worker may be silent before another may claim the read
SEAL_EVERY = 200_000  # candidates per changes-only version (decision 6a)


@dataclass(frozen=True)
class SliceLabels:
    """The labels a flow's `partition_labels` gave the slice of `values`, checked (`checked_labels`)."""

    values: Values
    labels: Mapping[str, str]


@dataclass(frozen=True)
class ReadSettings:
    """How a read goes: records per block, the lease's length, and candidates per changes-only seal."""

    block_size: int = BLOCK_SIZE
    lease_s: float = LEASE_S
    seal_every: int = SEAL_EVERY


@dataclass(frozen=True)
class ReadCounts:
    """What a read has done so far: records read, those unchanged from their state, and the candidates' keys."""

    records_read: int
    unchanged: int
    candidates: int


@dataclass(frozen=True)
class _Record:
    """One record read: its fields, key, fingerprint, and the values of its slice."""

    fields: Mapping[str, object]
    key: str
    fingerprint: bytes
    values: Values


@dataclass(frozen=True)
class _State:
    """A record's state at read time: its fingerprint, slice and whether it is at the source."""

    key: str
    fingerprint: bytes
    partition_id: UUID
    is_present: bool


@dataclass
class _SliceOfBlock:
    """What one block of the read holds for one open version: its counts, candidates and keys read."""

    version: VersionRow
    records_read: int = 0
    unchanged: int = 0
    refused: int = 0
    candidates: list[BlockRecord] = field(default_factory=list[BlockRecord])
    keys: list[tuple[str, bytes]] = field(default_factory=list[tuple[str, bytes]])
    blocks: list[NewBlock] = field(default_factory=list[NewBlock])


_NO_FINGERPRINT = bytes(32)  # a key read but set aside: listed so it is not deleted, its record not kept

_LOOK_UP = """
    SELECT key, fingerprint, partition_id, is_present FROM fcon.record_state
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND key = ANY(%(keys)s)
"""
# Whether an open version is a command's whose lease ran out: a version of no task, its worker
# silent past its lease (design decision 5). A task's is freed by what happens to its task, and a
# parked one has no lease.
_IS_ABANDONED = """version.lease_expires_at < statement_timestamp() AND NOT EXISTS (
        SELECT FROM fcon.task AS task WHERE task.tenant_id = %(tenant_id)s AND task.id = version.read_id
    ) AS is_abandoned"""
# The slice's open version of the way, and whether it is abandoned; not locked: a take-over locks its read's.
_OPEN_OF_PARTITION = f"""
    SELECT version.id, version.read_id, {_IS_ABANDONED}
    FROM fcon.version AS version
    WHERE version.tenant_id = %(tenant_id)s AND version.partition_id = %(partition_id)s AND version.state = 'open'
        AND version.way = %(way)s
"""  # noqa: S608  # the text put in is the module's own
# The other reads of the way, abandoned, holding one of the slices.
_ABANDONED_ON = f"""
    SELECT version.id, version.read_id, {_IS_ABANDONED}
    FROM fcon.version AS version
    WHERE version.tenant_id = %(tenant_id)s AND version.partition_id = ANY(%(partition_ids)s)
        AND version.state = 'open' AND version.way = %(way)s AND version.read_id <> %(read_id)s
"""  # noqa: S608  # the text put in is the module's own
# Every open version of the reads, locked in slice order, as a seal locks them, and whether each is abandoned.
_OPEN_OF_READS_LOCKED = f"""
    SELECT version.id, version.read_id, {_IS_ABANDONED}
    FROM fcon.version AS version
    WHERE version.tenant_id = %(tenant_id)s AND version.read_id = ANY(%(read_ids)s) AND version.state = 'open'
    ORDER BY version.partition_id, version.id
    FOR UPDATE OF version
"""  # noqa: S608  # the text put in is the module's own
# An open version of another way of one of the slices, where the opener's dataset takes no events by key
# or that version's package version's definition does not (#207): such a read notes no tickets of what it
# finds unchanged, so a read of another way beside it could leave an older copy last. Run once the
# opener's versions are committed, so of two opened at once the later sees the earlier.
_OTHER_WAY = """
    SELECT version.id, version.partition_id FROM fcon.version AS version
    WHERE version.tenant_id = %(tenant_id)s AND version.partition_id = ANY(%(partition_ids)s::uuid[])
        AND version.state = 'open' AND version.way <> %(way)s
        AND (%(is_pushed)s IS FALSE OR (version.package_version_id IS NOT NULL AND NOT EXISTS (
            SELECT FROM fcon.catalog_definition AS definition
            WHERE definition.tenant_id = %(tenant_id)s AND definition.package_version_id = version.package_version_id
                AND definition.entry_id = version.dataset_id
                AND definition.definition ->> 'event_kind' IN ('full', 'trigger'))))
    ORDER BY version.id LIMIT 1
"""
_LEASE = "SELECT statement_timestamp() + make_interval(secs => %(seconds)s) AS at"


@dataclass(frozen=True)
class _OtherWay:
    """An open version of another way, and its slice."""

    id: UUID
    partition_id: UUID


@dataclass(frozen=True)
class _Open:
    """A slice's open version of a way: its id, its read, and whether it is a command's whose lease ran out."""

    id: UUID
    read_id: UUID
    is_abandoned: bool | None  # None: a parked read's, with no lease


@dataclass(frozen=True)
class _At:
    """A time the database gave."""

    at: datetime


def _is_unchanged(state: _State | None, record_fingerprint: bytes, partition_id: UUID) -> bool:
    """Whether the record matches its state: present, with the same fingerprint, in the same slice."""
    return (
        state is not None
        and state.is_present
        and state.fingerprint == record_fingerprint
        and state.partition_id == partition_id
    )


@dataclass(frozen=True)
class Refused:
    """A record a read refused, by its key, with why: for a table's dataset, a key another row holds."""

    key: str
    reason: str


def key_held_elsewhere(key: str, holder: object, field: str) -> str:
    """Why a record of a table's row is refused: its key is another row's (slice-table, design decision 2)."""
    return f"key {key} is already {holder}'s; make keys unique per {field}, e.g. a key field that includes the {field}"


def _moved_from(state: _State | None, partition_id: UUID) -> UUID | None:
    """The slice a present record leaves when it is read in another, or None."""
    if state is not None and state.is_present and state.partition_id != partition_id:
        return state.partition_id
    return None


def _now(tx: Transaction) -> datetime:
    """The clock's time, as the store stamps it."""
    return cast(datetime, tx.stamp()["stamped_at"])


class AskAgain(Protocol):
    """How a read's own seals ask again for the records they were not sure of (newest-version-wins, decision 4).

    `keep` stores the questions in the seal's transaction, so the seal never commits without them;
    `follow_up` runs once that transaction is committed (adding their slices' seal tasks).
    """

    def keep(self, tx: Transaction, unsure: Sequence[str]) -> None:
        """Stores a question for each key in `unsure`, inside the seal's transaction."""
        ...

    def follow_up(self) -> None:
        """What follows the questions once the seal is committed."""
        ...


class Read:
    """One read of a dataset, from its start or its resumption to its seal or clean-up.

    It keeps the read's candidate keys (a key that is a candidate stays one for every later copy,
    so the last copy counts across blocks), its slices' partitions and its block counter.
    """

    def __init__(  # noqa: PLR0913  # where it runs, what it reads, its id, its settings and its way
        self, store: Store, context: Context, dataset: Dataset, read_id: UUID, settings: ReadSettings, way: Way = "read"
    ) -> None:
        self.read_id = read_id
        self.way = way
        self.cursor: object = None
        self.results: list[sealing.SliceResult] = []
        self.started_at = store.clock.now()  # the read's start, before its first record; kept by its seals
        # A read task's own slice: a block closing a time, or bringing a position, when no version is open
        # opens one there, so a seal elsewhere finds it; and the latest time its blocks closed through, for its own seals.
        self.home: Values | None = None
        # Where a changes-only read task's source was told to start: the slice's position less the look-back.
        self.start: JsonValue = None
        self.closed_through: datetime | None = None
        # The ticket drawn before the read's last question to its source, kept on each block that answers it (ADR 0053).
        self.asked: int | None = None
        # A complete read's list's asked ticket, once its list ended: its checks then go on from what is stored (decision 7).
        self.list_asked: int | None = None
        # Called first in each of the read's seals, part way or last, whose raise rolls it back: a command's check.
        self.seal_fence: Callable[[Transaction], object] | None = None
        # How its own seals ask again for what they were not sure of: a read task's, as its run's seal does; None asks nothing.
        self.asks_again: AskAgain | None = None
        # Cleans up the read holding a version (its slice, its id) when no task will seal it; whether it did (a read task's).
        self.frees: Callable[[UUID, UUID], bool] | None = None
        self._store = store
        self._context = context
        self._dataset = dataset
        self._settings = settings
        self._partitions: dict[str, Partition] = {}
        self._labels_waiting: dict[str, dict[str, str]] = {}  # given ahead of the block whose records meet the slice
        self._candidates: dict[str, Values] = {}  # the keys of the unsealed part's candidates, each with its slice
        self._held: dict[UUID, Partition] = {}  # the versions this read opened and has not sealed, by id
        self._blocks = 0
        self._is_complete = False
        self._records_read = 0
        self._unchanged = 0

    @contextmanager
    def _transaction(self) -> Generator[Transaction]:
        """A transaction of the read: should it roll back, the versions it opened are forgotten with it."""
        held = dict(self._held)
        try:
            with self._store.transaction(self._context) as tx:
                yield tx
        except BaseException:
            self._held = held
            raise

    def ask(self) -> None:
        """Draws the ticket of the read's next question to its source, in a transaction committed before it goes out.

        Each block written after it keeps it as its asked ticket (newest-version-wins, decision 1).
        """
        with self._transaction() as tx:
            self.asked = draw_ticket(tx)

    @property
    def dataset(self) -> Dataset:
        """The dataset the read writes into."""
        return self._dataset

    def add(self, records: Iterable[Mapping[str, object]]) -> None:
        """Adds the records in blocks of the settings' size, each with no cursor of its own."""
        for block in batched(records, self._settings.block_size, strict=False):
            self.add_block(block)

    def add_block(  # noqa: PLR0913  # what one block brings: records, cursor, position, closure, keys read, labels; its fence
        self,
        records: Sequence[Mapping[str, object]],
        cursor: object = None,
        position: object = None,
        fence: Callable[[Transaction], object] | None = None,
        closed_through: datetime | None = None,
        read_keys: Sequence[str] = (),
        labels: Sequence[SliceLabels] = (),
    ) -> list[Refused]:
        """Adds one block of records in one short transaction, with the read cursor and a renewed lease.

        `cursor` is where the source is after these records (kept so a resumed read goes on from
        it); `position`, the dataset position they bring the read to, moved when it seals, unless it
        is where the read started;
        `closed_through`, the time the source said it closed through, kept on each open version,
        the latest of the read, until its seal closes the dataset through it (webhooks decision 7);
        `read_keys`, every key the block read, those set aside included, which a complete read keeps
        in its key lists so a record it read but set aside is not taken as gone; `labels`, those the
        flow's code gives the slices the block names, kept on each slice this read met (others are
        no slice of its: left alone). A
        changes-only read whose candidates reach the settings' `seal_every` seals there.
        `fence`, when given, is called first in the block's transaction: a read task's lease
        renewal (host-boundary decision 6), whose raise rolls the block back.
        Gives the records refused: for a dataset read from a table, those whose key another row
        holds, which are neither written nor counted. Raises `ReadInProgressError` when a record's
        slice has another read open, `ValueError` for a record without its key or its slice's
        fields, and what `fence` raises.
        """
        if position == self.start:  # the source got nowhere: kept, it would go back by the look-back each time
            position = None
        rows = [self._record(fields) for fields in records]
        self._blocks += 1
        held_before = set(self._held)
        with self._freeing_met_slices(), self._transaction() as tx:
            if fence is not None:
                fence(tx)
            slices = {each.partition_id: _SliceOfBlock(each) for each in self._still_held(tx)}
            brings_more = closed_through is not None or position is not None  # than records
            self._take_over(tx, self._may_open(tx, rows, read_keys, home=brings_more))
            partition_ids = [self._version_for(tx, row.values, slices).version.partition_id for row in rows]
            self._label(tx, labels)
            if brings_more and not slices and self.home is not None:
                self._version_for(tx, self.home, slices)
            states = self._look_up(tx, rows)
            every_slice = list(partition_ids)
            rows, partition_ids, refused = self._own_keys(tx, rows, partition_ids, states)
            for partition_id in (Counter(every_slice) - Counter(partition_ids)).elements():
                slices[partition_id].refused += 1  # read, and refused: never kept, nor counted as read
            new_candidates = self._sort(rows, partition_ids, slices, states)
            self._keep_read_keys(tx, slices, set(read_keys) - {row.key for row in rows})
            answered = draw_ticket(tx)
            for part in slices.values():
                part.blocks = self._new_blocks(part, answered)
            write_blocks(tx, [block for part in slices.values() for block in part.blocks])
            self._renew(tx, slices.values(), cursor, position, closed_through)
        opened = [partition for version_id, partition in self._held.items() if version_id not in held_before]
        if opened:  # a slice its records met, as those it opened first, before anything of it is sealed
            self._refuse_other_ways(opened)
        self._candidates |= new_candidates
        self._records_read += sum(part.records_read for part in slices.values())
        self._unchanged += sum(part.unchanged for part in slices.values())
        self.cursor = cursor if cursor is not None else self.cursor
        self.closed_through = latest(self.closed_through, closed_through)
        if not self._is_complete and len(self._candidates) >= self._settings.seal_every:
            self.results += self._seal(position, read_through=False)
        return refused

    @property
    def is_complete(self) -> bool:
        """Whether the read is complete over its slices: a check of what its list lacked follows it."""
        return self._is_complete

    def ask_again(self, keys: Sequence[str], fence: Callable[[Transaction], object]) -> None:
        """Asks the source again for `keys` through the read's `asks_again`, in a transaction fenced as for `add_block`.

        For a delete a read reports where its source fetches by key: only the fetch's clear "not
        there" deletes (convention 21). A read with no `asks_again` asks nothing.
        """
        if not keys or self.asks_again is None:
            return
        with self._transaction() as tx:
            fence(tx)
            self.asks_again.keep(tx, keys)
        self.asks_again.follow_up()

    def add_deletes(
        self, keys: Sequence[str], fence: Callable[[Transaction], object] | None = None, *, counted: bool = True
    ) -> None:
        """Adds deletes of `keys` said by the source, in one short transaction, as a block of delete records.

        An event seal's read: a full event saying its record was deleted, or a key a fetch did not
        find (events-and-readiness, decision 4). Each delete goes into the version of the slice its
        record is in, as record state says; a key the dataset holds no present record of is
        nothing to delete, but for a pushed dataset, whose seal notes it as "not there" in the key's
        slice (newest-version-wins, design decision 3), and for a key this read already has a
        candidate of, which the delete, its later answer, supersedes (decision 2). `fence` is as for `add_block`. Deletes the
        reader says itself, not the source (`delete_missing`), are not `counted` as records read.
        A slice the deletes open is checked for a read of another way as a block's records' slices are
        (`_refuse_other_ways`).
        """
        if not keys:
            return
        self._blocks += 1
        held_before = set(self._held)
        with self._freeing_met_slices(), self._transaction() as tx:
            if fence is not None:
                fence(tx)
            slices = {each.partition_id: _SliceOfBlock(each) for each in self._still_held(tx)}
            states = {state.key: state for state in self._states_of(tx, keys)}
            present = [key for key in dict.fromkeys(keys) if key in states and states[key].is_present]
            held_in = {each.id: each for each in partitions(tx, list({states[key].partition_id for key in present}))}
            slice_by_key = {key: held_in[states[key].partition_id].values for key in present}
            answered_before = dict.fromkeys(key for key in keys if self._dataset.is_pushed or key in self._candidates)
            slice_by_key = {key: slice_of(self._dataset.scheme, key) for key in answered_before} | slice_by_key
            self._take_over(tx, [self._partition(tx, values) for values in slice_by_key.values()])
            for key, values in slice_by_key.items():
                part = self._version_for(tx, values, slices)
                part.records_read += int(counted)
                part.candidates.append(BlockRecord({self._dataset.key_field: key}, is_deleted=True))
            answered = draw_ticket(tx)
            for part in slices.values():
                part.blocks = self._new_blocks(part, answered)
            write_blocks(tx, [block for part in slices.values() for block in part.blocks])
            self._renew(tx, slices.values(), None, None, None)
        opened = [partition for version_id, partition in self._held.items() if version_id not in held_before]
        if opened:  # a slice its deletes met, checked as a block's records' are
            self._refuse_other_ways(opened)
        self._candidates |= slice_by_key
        self._records_read += len(slice_by_key) if counted else 0

    def delete_missing(self) -> None:
        """Says a delete of each record the read's complete slices hold that it lacked: the read is of the whole source.

        `fcon data read` in full reads a file that is the whole source, so a record it lacks is not
        there (newest-version-wins, design decision 7). Not counted as records read, so an empty
        read is still refused unless the dataset allows one.
        """
        with self._transaction() as tx:
            missing = missing_keys(tx, self._dataset, self.read_id, draw_ticket(tx))
        self.add_deletes(missing, counted=False)

    def end_list(self, fence: Callable[[Transaction], object]) -> None:
        """Keeps the list's asked ticket on the read's versions: its list has ended, and its checks start.

        A version with one is not cleaned up when an attempt ends; the next attempt takes it over
        and lists nothing again (newest-version-wins, design decision 7). `fence` is as for `add_block`.
        """
        with self._transaction() as tx:
            fence(tx)
            for version in self._still_held(tx):
                tx.update(VERSION, {"id": version.id}, {"list_asked": self.asked}, version.row_version)
        self.list_asked = self.asked

    def note_unanswered(self, keys: Sequence[str], fence: Callable[[Transaction], object]) -> list[str]:
        """Notes keys a check asked about that the source gave no answer for, for good: listed with no tickets; gives those noted.

        Each goes into the key list of the read's version of the slice its record is in, set aside
        (no fingerprint), so it is not asked again, and its kept tickets stay (decision 7). `fence`
        is as for `add_block`. A key whose slice the read has no version open of (one a fetch made
        meanwhile) is not noted, so it is no progress: it is asked again, its tries counted (#207 round 8).
        """
        self._blocks += 1
        with self._transaction() as tx:
            fence(tx)
            slices = [_SliceOfBlock(each) for each in self._still_held(tx)]
            states = self._states_of(tx, keys)
            for part in slices:
                part.keys = [
                    (each.key, _NO_FINGERPRINT) for each in states if each.partition_id == part.version.partition_id
                ]
                listed = NewBlock(part.version.id, self._blocks, "keys", len(part.keys), encode_keys(part.keys))
                part.blocks = [listed] if part.keys else []
            write_blocks(tx, [block for part in slices for block in part.blocks])
            self._renew(tx, slices, None, None, None)
        return [key for part in slices for key, _ in part.keys]

    def _still_held(self, tx: Transaction, *, locked: bool = False) -> list[VersionRow]:
        """The read's open versions, `locked` for a seal; raises `SliceTakenOverError` when one it opened was cleaned up by another read.

        Locked, a take-over committing meanwhile is waited for and seen: the seal never goes on without them.
        """
        versions = open_versions(tx, self.read_id, locked=locked)
        lost = self._held.keys() - {version.id for version in versions}
        if lost:
            partition = self._held[min(lost)]
            raise SliceTakenOverError(
                business_name(self._dataset.scheme, partition.values, partition.labels), min(lost)
            )
        return versions

    def _states_of(self, tx: Transaction, keys: Sequence[str]) -> list[_State]:
        """The record state of `keys`, looked up by dataset and key alone."""
        return tx.fetch_all(_State, _LOOK_UP, {"dataset_id": self._dataset.id, "keys": list(set(keys))})

    def _own_keys(
        self, tx: Transaction, rows: list[_Record], partition_ids: list[UUID], states: Mapping[str, _State]
    ) -> tuple[list[_Record], list[UUID], list[Refused]]:
        """The rows whose key no other row still in the dataset's table holds, with their slices; and the rest refused."""
        field = self._dataset.row_field
        moved = {
            row.key: states[row.key].partition_id
            for row, partition_id in zip(rows, partition_ids, strict=True)
            if field is not None and _moved_from(states.get(row.key), partition_id) is not None
        }
        if not moved:
            return rows, partition_ids, []
        # a slice stored before the dataset was read from a table has no row, so holds nothing
        holders = {each.id: each.values.get(cast(str, field)) for each in partitions(tx, list(set(moved.values())))}
        held = {
            key: holders[partition] for key, partition in moved.items() if holders[partition] in self._dataset.row_names
        }
        kept = [(row, each) for row, each in zip(rows, partition_ids, strict=True) if row.key not in held]
        refused = [
            Refused(row.key, key_held_elsewhere(row.key, held[row.key], cast(str, field)))
            for row in rows
            if row.key in held
        ]
        return [row for row, _ in kept], [each for _, each in kept], refused

    def counts(self) -> ReadCounts:
        """The read's counts so far, from its start in this process: a worker writes them on its task."""
        return ReadCounts(self._records_read, self._unchanged, len(self._candidates))

    def seal(self, position: object = None) -> list[sealing.SliceResult]:
        """Seals the read's open versions in one transaction; gives every seal's results of the read.

        `position`, when given, is the dataset position the read brings; else the last block's.
        Raises `EmptySliceError` when a complete read returned nothing for a slice that may not be
        emptied; the read stays open, for `clean_up`; and what `seal_fence` raises.
        """
        self.results += self._seal(position, read_through=True)
        return self.results

    def clean_up(self) -> None:
        """Ends the read without sealing it: its open versions cleaned up and their blocks removed."""
        clean_up_read(self._store, self._context, self.read_id)

    def _seal(self, position: object, *, read_through: bool) -> list[sealing.SliceResult]:
        """Seals the open versions in one transaction, then forgets their candidates: a new version starts from none.

        `read_through` is false for a seal partway through the read: the read's last seal keeps
        when it started on every slice it sealed (#37 review C9), and a task's read opens its slice's
        next version in the same transaction, holding the slice to its last seal (design decision 5).
        On any error nothing is written: the versions stay open and record state as it was.
        What the seal was not sure of is asked for again in its transaction (`asks_again`), so a seal
        partway that moves the position on never leaves an update behind unasked.
        Raises `SliceTakenOverError` when another read cleaned up a version of this one.
        """
        sealed_before = [result.partition_id for result in self.results]
        with self._transaction() as tx:
            if self.seal_fence is not None:
                self.seal_fence(tx)
            self._still_held(tx, locked=True)
            results = sealing.seal_in(
                tx,
                self._dataset,
                self.read_id,
                position,
                started_at=self.started_at,
                read_through=read_through,
                slices_read=sealed_before,
                closed_through=self.closed_through,
            )
            if self.asks_again is not None:
                self.asks_again.keep(tx, [key for result in results for key in result.unsure])
            self._held.clear()
            if not read_through and self.home is not None:
                self._take_over(tx, [self._partition(tx, self.home)])
                self._version_for(tx, self.home, {})
        self._candidates.clear()
        if self.asks_again is not None:
            self.asks_again.follow_up()
        return results

    def _record(self, fields: Mapping[str, object]) -> _Record:
        """One record's key, fingerprint and slice values."""
        key = record_key(fields, self._dataset.key_field)
        values = slice_of(self._dataset.scheme, key, fields)
        fingerprint = record_fingerprint(fields, self._dataset.shape, self._dataset.fingerprint_exclude)
        return _Record(fields, key, fingerprint, values)

    def _look_up(self, tx: Transaction, rows: Sequence[_Record]) -> dict[str, _State]:
        """The state of the block's keys, by key: looked up by dataset and key alone, without a lock."""
        return {state.key: state for state in self._states_of(tx, [row.key for row in rows])}

    def _version_for(self, tx: Transaction, values: Values, slices: dict[UUID, _SliceOfBlock]) -> _SliceOfBlock:
        """The block's part for the slice of `values`, opening a changes-only version there if the read has none."""
        partition = self._partition(tx, values)
        if partition.id not in slices:
            slices[partition.id] = _SliceOfBlock(self._open_version(tx, partition, "changes_only"))
        return slices[partition.id]

    def open_slices(self, slices: Sequence[Values]) -> None:
        """Makes the read a complete read of `slices`, opening a version of each, in one transaction.

        Raises `ReadInProgressError` when one of them is read already; then none is opened.
        """
        self._is_complete = True
        with self._transaction() as tx:
            opening = [self._partition(tx, values) for values in slices]
            self._take_over(tx, opening)
            for partition in opening:
                self._open_version(tx, partition, "complete")
        self._refuse_other_ways(opening)

    def open_changes(self, values: Values) -> None:
        """Opens the read's changes-only version of the slice of `values` now, before anything is read: its read lock.

        An event seal holds its slice this way from before it claims its events, so a second seal
        of the slice waits (events-and-readiness, decision 4). Raises `ReadInProgressError` when
        the slice is read already.
        """
        with self._transaction() as tx:
            partition = self._partition(tx, values)
            self._take_over(tx, [partition])
            self._open_version(tx, partition, "changes_only")
        self._refuse_other_ways([partition])

    @contextmanager
    def _freeing_met_slices(self) -> Generator[None]:
        """Lets a block's `ReadInProgressError` through, a slice it met held by a read of its way no task will seal cleaned up first.

        Around every transaction that may open a slice mid-read: a block's records (`add_block`) and its
        deletes (`add_deletes`). A seal partway reopens only the read's own slice, held till then.

        Such a read, an event seal's left open, is only left by a deployment (#207): the next try then
        opens the slice, where without this every try would meet it again (convention 19). A read still
        going is waited for, spending no try, as before.
        """
        try:
            yield
        except ReadInProgressError as err:
            if type(err) is ReadInProgressError and err.partition_id is not None and self.frees is not None:
                self.frees(err.partition_id, err.version_id)
            raise

    def _refuse_other_ways(self, opened: Sequence[Partition]) -> None:
        """Cleans up the read, raising `OtherWayInProgressError`, when a read of another way holds a slice it opened, one taking no events.

        Either of the two takes no events by key in its own version (#207). Such a read notes no
        tickets of what it finds unchanged, so a fetch or a comparison beside it could leave an older
        copy last: a poll planned before a deployment gave its dataset webhooks, and a webhook's fetch
        after it, take turns. Checked once the versions are committed, so of two reads opened at once
        the later always sees the earlier; both may step back, and try again. A read no task will seal
        (`frees`), such as a cancelled event seal's, is cleaned up first, once.
        """
        params = {"partition_ids": [each.id for each in opened], "way": self.way, "is_pushed": self._dataset.is_pushed}
        found = self._other_way(params)
        if found is not None and self.frees is not None and self.frees(found.partition_id, found.id):
            found = self._other_way(params)
        if found is None:
            return
        with self._transaction() as tx:  # only its own: a task's replacement may hold the same read id now
            clean_up_in(tx, self.read_id, only=set(self._held))
        partition = next(each for each in opened if each.id == found.partition_id)
        name = business_name(self._dataset.scheme, partition.values, partition.labels)
        raise OtherWayInProgressError(name, found.id, f'a read of another way holds the slice "{name}": {found.id}')

    def _other_way(self, params: Mapping[str, object]) -> _OtherWay | None:
        """The first open version of another way of the slices the read must not share (`_OTHER_WAY`); None for none."""
        with self._transaction() as tx:
            return tx.fetch_one(_OtherWay, _OTHER_WAY, params)

    def resume(self, tx: Transaction, versions: Sequence[VersionRow]) -> None:
        """Takes over the claimed open versions of a read whose worker died, renewing their leases.

        Rebuilds the read's kind, cursor, counts, closed-through time, partitions, candidate keys and
        block counter from them.
        """
        lease = self._lease(tx)
        for version in versions:
            tx.update(VERSION, {"id": version.id}, {"lease_expires_at": lease}, version.row_version)
        self.way = next((version.way for version in versions), self.way)
        self.list_asked = next((version.list_asked for version in versions if version.list_asked is not None), None)
        self.asked = draw_ticket(tx)  # it asks its source again from its cursor, once the transaction is committed
        self._is_complete = any(version.kind == "complete" for version in versions)
        self.started_at = min((version.read_started_at for version in versions), default=self.started_at)
        self.cursor = next((version.read_cursor for version in versions if version.read_cursor is not None), None)
        self._records_read = sum(version.records_read for version in versions)
        self._unchanged = sum(version.unchanged for version in versions)
        for version in versions:
            self.closed_through = latest(self.closed_through, version.closed_through)
        held_in = {each.id: each for each in partitions(tx, [version.partition_id for version in versions])}
        for partition in held_in.values():
            self._partitions[partition.values_key] = partition
        self._held = {version.id: held_in[version.partition_id] for version in versions}
        for block in stored_blocks(tx, [version.id for version in versions]):
            self._blocks = max(self._blocks, block.number)
            if block.kind == "records":
                keys = decode_fingerprints(block.data, self._dataset.key_field)
                self._candidates |= {str(key): self._held[block.version_id].values for key, _ in keys}

    def _open_version(self, tx: Transaction, partition: Partition, kind: VersionKind) -> VersionRow:
        """Opens a version of the slice for this read: its read lock of the read's way, with a lease and the read's start.

        Its caller has cleaned up first, at once, the commands whose lease ran out holding the
        slices it may open (`_take_over`, design decision 5); a lease that runs out after that is
        the ordinary read in progress, taken over by the next try (review 3, level 3.1). Raises
        `ReadInProgressError`, naming the open version, when the slice has another of the way.
        """
        found = tx.fetch_one(_Open, _OPEN_OF_PARTITION, {"partition_id": partition.id, "way": self.way})
        if found is not None:
            name = business_name(self._dataset.scheme, partition.values, partition.labels)
            raise ReadInProgressError(name, found.id, partition_id=partition.id)
        dataset = self._dataset
        values: dict[str, Any] = {
            "dataset_id": dataset.id,
            "partition_id": partition.id,
            "read_id": self.read_id,
            "kind": kind,
            "state": "open",
            "way": self.way,
            "package_version_id": dataset.package_version_id,
            "shape": None if dataset.shape is None else Jsonb(list(dataset.shape)),
            "lease_expires_at": self._lease(tx),
            "read_started_at": _now(tx),
        }
        key = tx.insert(VERSION, values)
        version = tx.fetch_one(VersionRow, "SELECT" + VERSION_COLUMNS + _BY_ID, {"id": key["id"]})
        if version is None:  # pragma: no cover - the row was inserted in this transaction
            raise LookupError(key["id"])
        self._held[version.id] = partition
        return version

    def _take_over(self, tx: Transaction, opening: Sequence[Partition]) -> None:
        """Cleans up the abandoned commands holding any of the slices about to open, their versions all locked at once first.

        Locked in one slice order, whichever slices each read meets first, two reads taking over
        the same commands never wait each for the other (adversarial review 1.8, review 2.1). A
        command none of whose versions is abandoned any more once locked, such as renewed by the
        command come back, is left as it is.
        """
        params = {"partition_ids": [each.id for each in opening], "way": self.way, "read_id": self.read_id}
        abandoned = {each.read_id for each in tx.fetch_all(_Open, _ABANDONED_ON, params) if each.is_abandoned}
        if not abandoned:
            return
        locked = tx.fetch_all(_Open, _OPEN_OF_READS_LOCKED, {"read_ids": sorted(abandoned)})
        for read_id in sorted(abandoned):
            if all(each.is_abandoned for each in locked if each.read_id == read_id):
                clean_up_in(tx, read_id)

    def _may_open(
        self, tx: Transaction, rows: Sequence[_Record], read_keys: Sequence[str], *, home: bool
    ) -> list[Partition]:
        """Every slice a block may open a version of, for one take-over of them all.

        Its records' slices, the read's own when the block brings more than records (`home`), and
        the slice of each key a pushed dataset's read lists.
        """
        met = [row.values for row in rows]
        if home and self.home is not None:
            met.append(self.home)
        if self._dataset.is_pushed:
            met += [slice_of(self._dataset.scheme, key) for key in read_keys]
        unique = {values_key(values): values for values in met}
        return [self._partition(tx, values) for values in unique.values()]

    def _label(self, tx: Transaction, labels: Sequence[SliceLabels]) -> None:
        """Keeps on each slice this read met the labels given for it, when they differ from those it has.

        Labels of a slice not met yet wait for the block that meets it: the host sends what its
        block's header has no room for in empty blocks ahead of it.
        """
        self._labels_waiting |= {values_key(each.values): dict(each.labels) for each in labels}
        for key in [each for each in self._labels_waiting if each in self._partitions]:
            given, met = self._labels_waiting.pop(key), self._partitions[key]
            if met.labels != given:
                self._partitions[key] = ensure_partition(tx, self._dataset.id, self._dataset.scheme, met.values, given)

    def _partition(self, tx: Transaction, values: Values) -> Partition:
        """The slice's row for `values`, made the first time any read sees them, then kept by the read."""
        key = values_key(values)
        if key not in self._partitions:
            self._partitions[key] = ensure_partition(tx, self._dataset.id, self._dataset.scheme, values)
        return self._partitions[key]

    def _sort(
        self,
        rows: Sequence[_Record],
        partition_ids: Sequence[UUID],
        slices: dict[UUID, _SliceOfBlock],
        states: Mapping[str, _State],
    ) -> dict[str, Values]:
        """Counts each record in its slice, then keeps each key's last copy as a candidate unless it is unchanged.

        A key already a candidate in this read stays one (design decision 1). Gives the keys that
        became candidates, each with its slice, for the read to keep once the block is written.
        """
        new_candidates: dict[str, Values] = {}
        last = {row.key: index for index, row in enumerate(rows)}
        for index, (row, partition_id) in enumerate(zip(rows, partition_ids, strict=True)):
            part = slices[partition_id]
            part.records_read += 1
            if part.version.kind == "complete" or self._dataset.is_pushed:
                part.keys.append((row.key, row.fingerprint))
            if last[row.key] != index:
                continue
            state = states.get(row.key)
            if row.key not in self._candidates and _is_unchanged(state, row.fingerprint, partition_id):
                part.unchanged += 1
                continue
            new_candidates[row.key] = row.values
            moved_from = _moved_from(state, partition_id)
            part.candidates.append(BlockRecord(dict(row.fields), moved_from=moved_from, fingerprint=row.fingerprint))
        return new_candidates

    def _keep_read_keys(self, tx: Transaction, slices: dict[UUID, _SliceOfBlock], unusable: set[str]) -> None:
        """Adds the keys the block read and kept no record of to a key list, with no fingerprint: never taken as different.

        `unusable` is the block's read keys less those of its passing records (review 5, level 1.1):
        a record set aside or skipped. A complete read lists them in its version; a pushed
        dataset's other reads in the slice of each key, so its seal notes their tickets
        (newest-version-wins, design decision 3); another read those it already has a candidate
        of, in the candidate's slice, so this later answer supersedes it (decision 2, review 4
        level 1.1).
        """
        complete = next((part for part in slices.values() if part.version.kind == "complete"), None)
        for key in sorted(unusable):
            if complete is not None:
                complete.keys.append((key, _NO_FINGERPRINT))
            elif self._dataset.is_pushed or key in self._candidates:
                values = self._candidates[key] if key in self._candidates else slice_of(self._dataset.scheme, key)
                self._version_for(tx, values, slices).keys.append((key, _NO_FINGERPRINT))

    def _new_blocks(self, part: _SliceOfBlock, answered: int) -> list[NewBlock]:
        """The block's blocks for one version: its candidates' records, and a complete read's keys; each with its tickets."""
        blocks: list[NewBlock] = []
        tickets = {"asked": self.asked, "answered": answered}
        if part.candidates:
            data = encode_records(part.candidates)
            blocks.append(NewBlock(part.version.id, self._blocks, "records", len(part.candidates), data, **tickets))
        if part.keys:
            keys = encode_keys(part.keys)
            blocks.append(NewBlock(part.version.id, self._blocks, "keys", len(part.keys), keys, **tickets))
        return blocks

    def _renew(
        self,
        tx: Transaction,
        parts: Iterable[_SliceOfBlock],
        cursor: object,
        position: object,
        closed_through: datetime | None,
    ) -> None:
        """Writes each open version's counts, blocks, read cursor, position and closed-through time; renews its lease."""
        lease = self._lease(tx)
        for part in parts:
            version = part.version
            values: dict[str, object] = {
                "records_read": version.records_read + part.records_read,
                "unchanged": version.unchanged + part.unchanged,
                "records_refused": version.records_refused + part.refused,
                "block_count": version.block_count + len(part.blocks),
                "lease_expires_at": lease,
            }
            if cursor is not None:
                values["read_cursor"] = Jsonb(cursor)
            if position is not None:
                values["position"] = Jsonb(position)
            if closed_through is not None:
                values["closed_through"] = latest(version.closed_through, closed_through)
            tx.update(VERSION, {"id": version.id}, values, version.row_version)

    def _lease(self, tx: Transaction) -> datetime:
        """When a lease renewed now expires, by the database's clock, which judges it too (ADR 0029)."""
        found = tx.fetch_one(_At, _LEASE, {"seconds": self._settings.lease_s})
        assert found is not None  # noqa: S101 - the query gives one row
        return found.at


_BY_ID = "FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def clean_up_read(store: Store, context: Context, read_id: UUID) -> None:
    """Ends the read `read_id` without sealing it: its open versions cleaned up and their blocks removed.

    In a transaction of its own. A read with nothing open is left as it is.
    """
    with store.transaction(context) as tx:
        clean_up_in(tx, read_id)


def clean_up_in(tx: Transaction, read_id: UUID, *, only: Collection[UUID] | None = None) -> None:
    """Cleans up the read `read_id`'s open versions and removes their blocks, in the caller's transaction.

    Its lookups' snapshot pins are let go, so a read that never seals keeps no state from
    compaction; a retry of it pins its lookups' commits again (route-transforms, decision 4).
    Given `only`, just those of its versions: a worker that may have lost its task's lease cleans up
    what it opened, never what the task's next claim opened under the same read id (#207 round 9).
    """
    every = open_versions(tx, read_id)
    versions = [each for each in every if only is None or each.id in only]
    remove_blocks(tx, [version.id for version in versions])
    for version in versions:
        move_state(tx, version, "cleaned_up", {"lease_expires_at": None})
    if len(versions) == len(every):  # the pins stay while another claim's versions are open
        lookups.release(tx, lookups.of_read(read_id))


def park_read(tx: Transaction, read_id: UUID) -> None:
    """Keeps the read's open versions for its task, which waits for a budget: their lease let go, as no worker holds them.

    They stay their slices' read locks, with their blocks and cursor, and the task's next claim
    resumes the read (`resume_parked`). In the caller's transaction, the one that parks the task.
    """
    for version in open_versions(tx, read_id):
        tx.update(VERSION, {"id": version.id}, {"lease_expires_at": None}, version.row_version)


_PARKED = (
    "SELECT"
    + VERSION_COLUMNS
    + """FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND state = 'open'
    AND (lease_expires_at IS NULL OR list_asked IS NOT NULL) ORDER BY partition_id"""
)


def resume_parked(  # noqa: PLR0913  # where it runs, the read's dataset and id, its settings, the claim's transaction
    tx: Transaction,
    store: Store,
    context: Context,
    dataset: Dataset,
    read_id: UUID,
    settings: ReadSettings = ReadSettings(),  # frozen, so one shared default is safe
) -> Read | None:
    """The read `read_id` its task parked for a budget (`park_read`), resumed from its cursor; None when it parked none.

    A complete read whose list had ended is taken over too, however its last attempt ended: its
    checks go on from what is stored (newest-version-wins, design decision 7).

    In the caller's transaction, fenced by the task's claim; the versions' leases are renewed.
    """
    versions = tx.fetch_all(VersionRow, _PARKED, {"read_id": read_id})
    if not versions:
        return None
    read = Read(store, context, dataset, read_id, settings)
    read.resume(tx, versions)
    return read


def start_read(  # noqa: PLR0913  # a read task gives its own id and its way beside the read's settings
    store: Store,
    context: Context,
    dataset: Dataset,
    slices: Sequence[Values] | None = None,
    settings: ReadSettings = ReadSettings(),  # frozen, so one shared default is safe
    read_id: UUID | None = None,
    way: Way = "read",
    seal_fence: Callable[[Transaction], object] | None = None,
) -> Read:
    """Starts a read of the dataset in `way`: a complete read of `slices`, or a changes-only read when None.

    A complete read opens a version of each slice it covers at once, so a slice read already in
    that way is refused before anything is read (`ReadInProgressError`). Its versions are kept
    under `read_id`, a read task's own id (engine-tasks, decision 2), or a new one. The ticket of
    its first question is drawn last, committed before the source is asked. `seal_fence` is
    called first in every seal of the read (`Read.seal_fence`).
    """
    read = Read(store, context, dataset, new_id() if read_id is None else read_id, settings, way)
    read.seal_fence = seal_fence
    if slices is not None:
        read.open_slices(slices)
    read.ask()
    return read
