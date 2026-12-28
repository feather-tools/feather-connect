"""Sealing a read: all its open versions in one transaction, the commit number given last.

Stored-versions design decisions 1, 3, 6, 7 and 8, ADRs 0022 and 0024; newest-version-wins, design
decisions 2 and 3 (ADR 0053). `seal_in` takes the sealing lock of each slice in partition id order
(`lock_partitions`), copies the read's candidates into a temporary table, keeps each key's last
copy, and compares it under the lock with record state by the rule of `tickets`: the same content
is unchanged, and moves the kept tickets up to the later of each; a copy asked after the kept
answer wins, written set-based to record state, or deleted when it is a "gone" the source said (a
delete record the read wrote); one answered before the kept one was asked is older, left out; any
other is one the seal is not sure of, left out, and given back in its slice's result for its caller
to ask for again. A pushed dataset's read also keeps the key and fingerprint of every record it
found unchanged, or set aside (no fingerprint, never taken as different): unless older, one whose
kept record changed since has no copy to write, so the seal is not sure of it; and a "gone" or an
unusable record the hub never held is noted as "not there", a row of record state shown on no page.
A complete read deletes nothing it did not get a "gone" for. Rows that are not changes are listed on their blocks as left
out, and new records as added. Each version with changes gets its number from its slice's counter; one with none is not
stored. Every slice the read had a version of, stored or not, and the dataset's progress row keep when the read started
(`last_read_at`, events-and-readiness decision 6): the earliest the read itself says, its read task's done attempt
started, or a version of it was opened; so does a read that found nothing. Last, the progress row gives the commit number and takes the position; then
each version is sealed through `tx.update`, its one audit record, with its counts; last, each route's
deliveries of the stored versions are made (`fcon_server.delivery.making`). Nothing is
written per row in the audit log, and the log line names counts, never a record's content or key.
Before the progress row, the dataset's closure moves forward to the latest time the read's
versions said their source closed through, when one did (webhooks decision 7).
"""

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.core.partitions import business_name
from fcon_server.data import lookups
from fcon_server.data.blocks import MOVED_FROM, decode_column, decode_fingerprints, decode_keys, with_moved_from
from fcon_server.data.partitions import Partition
from fcon_server.data.versions import (
    VERSION_COLUMNS,
    Counts,
    Dataset,
    EmptySliceError,
    StoredBlock,
    VersionKind,
    VersionRow,
    move_state,
    partitions,
    remove_blocks,
    stored_blocks,
)
from fcon_server.delivery.making import Sealed, add_deliveries
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DATASET_CLOSURE, DATASET_PROGRESS, PARTITION
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.data")

SEALING_LOCK_CLASS = 35  # the advisory lock class of sealing locks (issue 35); another class never clashes
SLOW_SEAL_S = 10.0  # a seal longer than this is logged as a warning (design § Risks)
_timer = time.perf_counter


@dataclass(frozen=True)
class SliceResult:
    """What a seal did to one slice: its name, the version's kind, its counts, and its number and commit.

    `number`, `commit_number` and `version_id` are None when nothing changed: no version is stored.
    `older` counts the copies left out as older than the kept record; `unsure` are the keys the seal
    was not sure of, left out, for its caller to ask for again (newest-version-wins, decision 4).
    """

    name: str
    partition_id: UUID
    kind: VersionKind
    counts: Counts
    number: int | None
    commit_number: int | None
    version_id: UUID | None
    older: int = 0
    unsure: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Tally:
    """One version's candidates as the comparison left them, and the slices its moved records came from."""

    version_id: UUID
    added: int
    changed: int
    unchanged: int
    older: int
    moved_from: list[UUID] | None
    unsure: list[str] | None


@dataclass(frozen=True)
class _Deleted:
    """A record a seal deleted: its key and the version whose slice it was in."""

    key: str
    version_id: UUID


@dataclass(frozen=True)
class _Progress:
    """The dataset's progress row: its last commit number, when its last sealed read started, and its version."""

    last_commit_number: int
    last_read_at: datetime | None
    row_version: int


@dataclass(frozen=True)
class _Started:
    """When a read task's done attempt started, or None."""

    started_at: datetime | None


@dataclass
class _Sealing:
    """One seal's work in progress: the read's versions, their slices, when it started, and what each came to."""

    dataset: Dataset
    versions: list[VersionRow]
    partitions: dict[UUID, Partition]
    position: object
    read_started_at: datetime
    read_through: bool = True
    slices_read: tuple[UUID, ...] = ()
    tallies: dict[UUID, _Tally] = field(default_factory=dict[UUID, _Tally])
    deleted: dict[UUID, list[str]] = field(default_factory=dict[UUID, list[str]])
    numbers: dict[UUID, int] = field(default_factory=dict[UUID, int])

    def name(self, version: VersionRow) -> str:
        """The business name of the version's slice."""
        partition = self.partitions[version.partition_id]
        return business_name(self.dataset.scheme, partition.values, partition.labels)

    def counts(self, version: VersionRow) -> Counts:
        """The version's counts: records read and unchanged at read time, the rest from the seal."""
        tally = self.tallies.get(version.id, _Tally(version.id, 0, 0, 0, 0, None, None))
        deleted = len(self.deleted.get(version.id, []))
        return Counts(version.records_read, tally.added, tally.changed, deleted, version.unchanged + tally.unchanged)


_OPEN_FOR_SEALING = (
    "SELECT"
    + VERSION_COLUMNS
    + """FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND state = 'open'
    ORDER BY partition_id FOR UPDATE"""
)
_LOCK = "SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(partition_id)s::text))"


def lock_dataset(tx: Transaction, dataset_id: UUID) -> None:
    """Takes the dataset's sealing lock until the transaction ends: a table's dataset seals one read at a time.

    Without it, two stores sealing one new key at once would both find it new, and the later
    write would move it to its store (slice-table, design decision 2). Taken before any slice's
    lock, so it never waits while holding one.
    """
    tx.execute(_LOCK, {"lock_class": SEALING_LOCK_CLASS, "partition_id": dataset_id})


def lock_partitions(tx: Transaction, partition_ids: Sequence[UUID]) -> None:
    """Takes the sealing lock of each partition, in partition id order, until the transaction ends.

    The order is what keeps two seals of the same slices from deadlocking whatever order they were
    given in (ADR 0024). Two partitions whose keys share a 32-bit hash wait for each other, harmlessly.
    """
    for partition_id in sorted(set(partition_ids)):
        tx.execute(_LOCK, {"lock_class": SEALING_LOCK_CLASS, "partition_id": partition_id})


def seal_in(  # noqa: PLR0913  # the read's parts, each said by name past `position`
    tx: Transaction,
    dataset: Dataset,
    read_id: UUID,
    position: object = None,
    *,
    started_at: datetime | None = None,
    read_through: bool = True,
    slices_read: Sequence[UUID] = (),
    closed_through: datetime | None = None,
) -> list[SliceResult]:
    """Seals every open version of the read in the caller's transaction, logs each slice's seal, and gives its result.

    `position` is the dataset position the read brings, or None for the one its last block
    recorded; `started_at` when the read started, when its caller knows (an in-process read).
    `read_through` is false for a seal partway through a changes-only read: it keeps no last
    read, as the read may still fail (#37 review C9); the read's last seal keeps it on every
    slice of its versions and of `slices_read`, those its earlier seals sealed. `closed_through`
    is the time the read's blocks said their source closed through, when the read seals in the
    process that read it; its versions keep it for a seal elsewhere.
    The read's lookups' snapshot pins are let go; its lookup pins stay, naming what its versions
    looked up (route-transforms, decision 4).

    What it writes commits or rolls back with the caller's transaction: a seal task's ends the
    task in it (engine-tasks, decision 4). Raises `EmptySliceError`, before anything is written,
    when a complete read returned nothing for a slice of a dataset that does not allow an empty
    one; then the versions stay open and record state as it was.
    """
    started = _timer()
    ending = _Ending(started_at, read_through, tuple(slices_read), closed_through)
    results = _seal(tx, dataset, read_id, position, ending)
    lookups.release(tx, lookups.of_read(read_id))  # its versions keep the pins' commits
    seconds = _timer() - started
    for result in results:
        _log(dataset, result, seconds)
    return results


def _log(dataset: Dataset, result: SliceResult, seconds: float) -> None:
    """Logs one slice's seal: dataset, partition, version, commit and counts; a warning when slow."""
    level = logging.WARNING if seconds > SLOW_SEAL_S else logging.INFO
    counts = result.counts
    logger.log(
        level,
        "sealed dataset %s partition %s: version %s (number %s, commit %s), %d read, %d added, %d changed,"
        " %d deleted, %d unchanged, %d older, %d not sure, %.1f s",
        dataset.id,
        result.partition_id,
        result.version_id,
        result.number,
        result.commit_number,
        counts.records_read,
        counts.added,
        counts.changed,
        counts.deleted,
        counts.unchanged,
        result.older,
        len(result.unsure),
        seconds,
    )


_ATTEMPT_STARTED = """
    SELECT min(started_at) AS started_at FROM fcon.task_attempt
    WHERE tenant_id = %(tenant_id)s AND task_id = %(read_id)s AND outcome = 'done'
"""


def _said_start(tx: Transaction, read_id: UUID, started_at: datetime | None) -> datetime | None:
    """When the read started, as said apart from its versions: the earlier of `started_at` and its read task's done attempt's start.

    A changes-only read opens a version at its first record, which may come long after it
    started, or never; a hosted read's start is known by its task's attempt. None when neither says.
    """
    attempt = tx.fetch_one(_Started, _ATTEMPT_STARTED, {"read_id": read_id})
    found = [each for each in (started_at, None if attempt is None else attempt.started_at) if each is not None]
    return min(found, default=None)


@dataclass(frozen=True)
class _Ending:
    """What the caller says of the read: when it started, if known; whether it ends here; the slices it sealed before."""

    started_at: datetime | None
    read_through: bool
    slices_read: tuple[UUID, ...]
    closed_through: datetime | None = None


@dataclass(frozen=True)
class _TaskSlice:
    """The slice a read task reads."""

    partition_id: UUID


_READ_TASK_SLICE = """
    SELECT partition_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(read_id)s AND kind = 'read'
"""


def _slices_read(tx: Transaction, read_id: UUID, ending: _Ending) -> tuple[UUID, ...]:
    """The slices a read's end keeps its start on beyond its open versions': its earlier seals', and its task's.

    A read task reads its own slice, a row of a table of slices for one (#94), even when it finds
    nothing, so readiness can tell that row's read from another's (#37 review C10).
    """
    task = tx.fetch_one(_TaskSlice, _READ_TASK_SLICE, {"read_id": read_id})
    return ending.slices_read if task is None else (*ending.slices_read, task.partition_id)


def _seal(tx: Transaction, dataset: Dataset, read_id: UUID, position: object, ending: _Ending) -> list[SliceResult]:
    """The seal's statements, in the design's order, inside the caller's transaction."""
    tx.insert_if_absent(DATASET_PROGRESS, {"dataset_id": dataset.id})
    versions = tx.fetch_all(VersionRow, _OPEN_FOR_SEALING, {"read_id": read_id})
    said = _said_start(tx, read_id, ending.started_at)
    slices_read = _slices_read(tx, read_id, ending)
    if not versions:
        if said is not None and ending.read_through:  # a read that found nothing still read the dataset through
            # slices, closure, then progress, as a seal that stores a version locks them: never a deadlock (#37 adversarial B7)
            _note_slices(tx, slices_read, said)
            _close(tx, dataset.id, versions, ending.closed_through)
            _note_read(tx, dataset.id, said)
        else:
            _close(tx, dataset.id, versions, ending.closed_through)
        return []
    if position is None:
        position = next((version.position for version in versions if version.position is not None), None)
    found = {partition.id: partition for partition in partitions(tx, [v.partition_id for v in versions])}
    opened = min(version.read_started_at for version in versions)
    read_started_at = opened if said is None else min(said, opened)
    sealing = _Sealing(dataset, versions, found, position, read_started_at, ending.read_through, slices_read)
    _refuse_empty(sealing)
    if dataset.row_field is not None:
        lock_dataset(tx, dataset.id)
    lock_partitions(tx, [version.partition_id for version in versions])
    blocks = stored_blocks(tx, [version.id for version in versions])
    _compare(tx, sealing, blocks)
    _number(tx, sealing)
    _close(tx, dataset.id, versions, ending.closed_through)
    commit_number = _commit(tx, sealing)
    results = _finish(tx, sealing, commit_number)
    add_deliveries(tx, dataset.id, _stored(sealing, results))
    return results


def _stored(sealing: _Sealing, results: Sequence[SliceResult]) -> list[Sealed]:
    """The versions the seal stored, for their deliveries: each with its commit and the slices it moved records from."""
    stored: list[Sealed] = []
    for result in results:
        if result.version_id is None or result.commit_number is None:
            continue
        tally = sealing.tallies.get(result.version_id)
        moved_from = tuple(sorted(tally.moved_from or [])) if tally else ()
        stored.append(Sealed(result.version_id, result.partition_id, result.kind, result.commit_number, moved_from))
    return stored


def _refuse_empty(sealing: _Sealing) -> None:
    """Refuses a complete read that kept nothing in all its slices together, unless the dataset allows it (R3.9).

    The rule is the read's, not each slice's: one source read once may rightly leave a slice
    empty (ADR 0061). Records count in every version of the read, also the changes-only versions of
    slices it found for the first time. The refusal names the read's first complete slice, and says
    so when the read refused records, other stores of the dataset's table holding every key it read (#94).
    """
    complete = [version for version in sealing.versions if version.kind == "complete"]
    if sealing.dataset.allows_empty or not complete or any(version.records_read for version in sealing.versions):
        return
    refused = any(version.records_refused for version in sealing.versions)
    raise EmptySliceError(sealing.name(complete[0]), held_elsewhere=refused)


_CANDIDATES = """
    CREATE TEMPORARY TABLE seal_candidate (
        tenant_id text NOT NULL, version_id uuid NOT NULL, partition_id uuid NOT NULL, block_id uuid NOT NULL,
        block_created_at timestamptz NOT NULL, row_index integer NOT NULL, key text COLLATE pg_c_utf8 NOT NULL,
        fingerprint bytea, asked bigint, answered bigint, has_copy boolean NOT NULL, new_id uuid NOT NULL,
        outcome text, old_partition_id uuid
    ) WITH (fillfactor = 50) ON COMMIT DROP
"""
_CANDIDATE_COLUMNS = (
    "version_id",
    "partition_id",
    "block_id",
    "block_created_at",
    "row_index",
    "key",
    "fingerprint",
    "asked",
    "answered",
    "has_copy",
    "new_id",
    "outcome",
)
SET_ASIDE = bytes(32)  # the fingerprint of a key read but set aside, or skipped: never taken as different
NOT_THERE = UUID(int=0)  # the version of a record never held that a source said was gone or unusable: none
# Under the sealing lock: record state as it is now decides, not as the read saw it (decision 1), and
# the tickets order the copy against it (`tickets.compare`, newest-version-wins decision 2). A
# candidate with no fingerprint is a "gone" the source said; one with no copy, a key the read found
# unchanged, which can only be unchanged still, older, or not sure. An answer of the same content settles
# its record all the same: in the same statement, the kept tickets move up to the later of each, in place
# (newest-version-wins, decision 3), so an older copy never gets past it; a first load keeps nothing to move.
_COMPARE = """
    WITH marked AS (
        UPDATE pg_temp.seal_candidate c SET old_partition_id = s.partition_id, outcome = CASE
            WHEN CASE WHEN c.fingerprint IS NULL THEN NOT s.is_present
                    WHEN c.fingerprint = %(set_aside)s THEN true
                    ELSE s.is_present AND s.fingerprint = c.fingerprint AND s.partition_id = c.partition_id END
                THEN 'unchanged'
            WHEN c.answered < s.asked THEN 'older'
            WHEN c.has_copy AND (s.answered IS NULL OR c.asked > s.answered OR c.asked = s.asked) THEN CASE
                WHEN c.fingerprint IS NULL THEN 'deleted' WHEN NOT s.is_present THEN 'added' ELSE 'changed' END
            ELSE 'not_sure' END
        FROM fcon.record_state s
        WHERE c.tenant_id = %(tenant_id)s AND c.outcome IS NULL
            AND s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s AND s.key = c.key
        RETURNING s.id AS state_id, c.outcome, c.asked, c.answered
    )
    UPDATE fcon.record_state s SET asked = greatest(s.asked, m.asked), answered = greatest(s.answered, m.answered),
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = s.row_version + 1
    FROM marked m
    WHERE m.outcome = 'unchanged' AND s.tenant_id = %(tenant_id)s AND s.id = m.state_id
        AND (s.asked IS DISTINCT FROM greatest(s.asked, m.asked) OR s.answered IS DISTINCT FROM greatest(s.answered, m.answered))
"""
# A dataset read from a table: a key another row's slice holds stays that row's while that row is
# still in the table, and this copy is left out (slice-table, design decision 2; the read refuses it too, when it sees the state first).
_HELD_ELSEWHERE = """
    UPDATE pg_temp.seal_candidate SET outcome = 'superseded'
    WHERE tenant_id = %(tenant_id)s AND outcome = 'changed' AND old_partition_id <> partition_id
        AND EXISTS (
            SELECT FROM fcon.record_state s
            JOIN fcon.partition p ON p.tenant_id = s.tenant_id AND p.id = s.partition_id
            WHERE s.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s
                AND s.key = seal_candidate.key AND s.is_present
                AND p."values" ->> %(row_field)s = ANY(%(row_names)s::text[])
        )
"""
# A key the dataset never held: a record is added; a "gone" or an unusable record is noted as not there
# in a pushed dataset, whose reads overlap, and left out in another, which keeps no row for it (decision 3).
_NEW = """
    UPDATE pg_temp.seal_candidate SET outcome = CASE
        WHEN fingerprint IS NOT NULL AND fingerprint <> %(set_aside)s THEN 'added'
        WHEN %(is_pushed)s THEN 'noted' ELSE 'superseded' END
    WHERE outcome IS NULL
"""
_WRITE_STATE = """
    INSERT INTO fcon.record_state AS s (tenant_id, id, dataset_id, key, partition_id, fingerprint, changed_version_id,
        is_present, asked, answered, created_at, created_by, updated_at, updated_by, row_version)
    SELECT c.tenant_id, c.new_id, %(dataset_id)s, c.key, c.partition_id, c.fingerprint, c.version_id, true,
        c.asked, c.answered, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1
    FROM pg_temp.seal_candidate c WHERE c.tenant_id = %(tenant_id)s AND c.outcome IN ('added', 'changed')
    ON CONFLICT (tenant_id, dataset_id, key) DO UPDATE SET partition_id = EXCLUDED.partition_id,
        fingerprint = EXCLUDED.fingerprint, changed_version_id = EXCLUDED.changed_version_id, is_present = true,
        asked = EXCLUDED.asked, answered = EXCLUDED.answered,
        updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by, row_version = s.row_version + 1
"""
# A record never held that the source said was gone or unusable (newest-version-wins, decision 3):
# a row not there, of no version, so no page shows it, keeping the answer's tickets.
_NOT_THERE = """
    INSERT INTO fcon.record_state (tenant_id, id, dataset_id, key, partition_id, fingerprint, changed_version_id,
        is_present, asked, answered, created_at, created_by, updated_at, updated_by, row_version)
    SELECT c.tenant_id, c.new_id, %(dataset_id)s, c.key, c.partition_id, %(set_aside)s, %(not_there)s, false,
        c.asked, c.answered, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1
    FROM pg_temp.seal_candidate c WHERE c.tenant_id = %(tenant_id)s AND c.outcome = 'noted'
"""
# The deletes the source said, each in the version of the slice its record was in, or of the whole
# slice where the read had only the key to go by (#207 decision 4): the record moves there with its
# delete, so a copy found again in its value's slice waits behind the delete's delivery (ADR 0061).
_SAID_DELETES = """
    UPDATE fcon.record_state s SET is_present = false, changed_version_id = c.version_id,
        partition_id = c.partition_id, asked = c.asked, answered = c.answered,
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = s.row_version + 1
    FROM pg_temp.seal_candidate c
    WHERE c.tenant_id = %(tenant_id)s AND c.outcome = 'deleted'
        AND s.tenant_id = %(tenant_id)s AND s.dataset_id = %(dataset_id)s AND s.key = c.key
    RETURNING s.key, c.version_id
"""
# Rows that are not changes are left out; added rows are listed so a version's records can be shown
# as added or changed (`listing`).
_LEFT_OUT = """
    UPDATE fcon.record_block b SET
        left_out_rows = coalesce(l.left_out, '{}'), added_rows = coalesce(l.added, '{}')
    FROM (SELECT block_id, block_created_at,
            array_agg(row_index ORDER BY row_index) FILTER (WHERE outcome NOT IN ('added', 'changed', 'deleted'))
                AS left_out,
            array_agg(row_index ORDER BY row_index) FILTER (WHERE outcome = 'added') AS added
        FROM pg_temp.seal_candidate WHERE tenant_id = %(tenant_id)s AND has_copy GROUP BY block_id, block_created_at) l
    WHERE b.tenant_id = %(tenant_id)s AND b.id = l.block_id AND b.created_at = l.block_created_at
"""
# A key a read found unchanged was counted so when read; the rest are counted here. A version moves
# records from each other slice that last held one of its keys, a delete's or a key added back's too,
# so its delivery waits behind that slice's earlier ones (ADR 0061 point 4).
_TALLY = """
    SELECT version_id, count(*) FILTER (WHERE outcome = 'added') AS added,
        count(*) FILTER (WHERE outcome = 'changed') AS changed,
        count(*) FILTER (WHERE outcome IN ('unchanged', 'noted') AND has_copy) AS unchanged,
        count(*) FILTER (WHERE outcome = 'older') AS older,
        array_agg(DISTINCT old_partition_id)
            FILTER (WHERE outcome IN ('added', 'changed', 'deleted') AND old_partition_id <> partition_id) AS moved_from,
        array_agg(key ORDER BY key) FILTER (WHERE outcome = 'not_sure') AS unsure
    FROM pg_temp.seal_candidate WHERE tenant_id = %(tenant_id)s GROUP BY version_id
"""


# Each row written that moved its record from another slice, with the slice it moved from by record
# state under the sealing lock: what the read saw may be stale, another read having moved it since.
_MOVED_ROWS = """
    SELECT block_id, row_index, old_partition_id FROM pg_temp.seal_candidate
    WHERE tenant_id = %(tenant_id)s AND has_copy AND outcome IN ('added', 'changed', 'deleted')
        AND old_partition_id <> partition_id
"""
_BLOCK_DATA = """
    UPDATE fcon.record_block SET data = %(data)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND created_at = %(created_at)s
"""


@dataclass(frozen=True)
class _MovedRow:
    """A records block's row whose record the seal moves from another slice."""

    block_id: UUID
    row_index: int
    old_partition_id: UUID


def _fix_moves(tx: Transaction, blocks: Sequence[StoredBlock]) -> None:
    """Writes the seal's word on where each record moved from into its block, where the read saw another (ADR 0061).

    A read notes the slice it found a record held in; a read sealed meanwhile may have moved it, or a
    delete noted in the whole slice may not have known its slice. A slice's snapshot removes a record
    another slice's version moved from it by that row's word, so it must be the seal's.
    """
    moved: dict[UUID, dict[int, UUID]] = {}
    for row in tx.fetch_all(_MovedRow, _MOVED_ROWS, {}):
        moved.setdefault(row.block_id, {})[row.row_index] = row.old_partition_id
    for block in blocks:
        rows = moved.get(block.id)
        if not rows:
            continue
        seen = decode_column(block.data, MOVED_FROM)
        stale = {index: partition_id for index, partition_id in rows.items() if seen[index] != str(partition_id)}
        if stale:
            params = {"id": block.id, "created_at": block.created_at, "data": with_moved_from(block.data, stale)}
            tx.execute(_BLOCK_DATA, params)


def _candidate_rows(sealing: _Sealing, blocks: Sequence[StoredBlock]) -> list[tuple[object, ...]]:
    """A row for each record of the read's records blocks, and the key list entries that are a key's last answer.

    Within one read, a key's last answer wins, whatever form it takes (newest-version-wins,
    decision 2): blocks come in the order the read wrote them, a block's key list before its
    records, so a record and its listing in one block are one answer, its record. Every records
    copy that is not its key's last answer is `superseded`. A key list entry is kept when it is
    its key's last answer: a key read but set aside, or skipped, after an earlier copy or delete;
    or any key of a pushed dataset's read, found unchanged or set aside, with no copy. Each
    record's key and fingerprint are read from the block's two columns alone.
    """
    partition_of = {version.id: version.partition_id for version in sealing.versions}
    rows: list[list[object]] = []
    last: dict[str, int | list[object]] = {}  # a key's last answer: its records row's index, or its key list entry
    for block in blocks:
        tickets = [block.asked, block.answered]
        head = [block.version_id, partition_of[block.version_id], block.id, block.created_at]
        if block.kind == "records":
            for index, (value, fingerprint) in enumerate(decode_fingerprints(block.data, sealing.dataset.key_field)):
                last[str(value)] = len(rows)
                rows.append([*head, index, str(value), fingerprint, *tickets, True])
            continue
        for index, (key, fingerprint) in enumerate(decode_keys(block.data)):
            if sealing.dataset.is_pushed or key in last:
                last[key] = [*head, index, key, fingerprint, *tickets, False]
    found = [
        (*row, new_id(), None if last[cast(str, row[5])] == index else "superseded") for index, row in enumerate(rows)
    ]
    return found + [(*entry, new_id(), None) for entry in last.values() if isinstance(entry, list)]


def _compare(tx: Transaction, sealing: _Sealing, blocks: Sequence[StoredBlock]) -> None:
    """Compares the candidates with record state by their tickets, writes what wins, notes the rest, and marks it left out."""
    tx.execute(_CANDIDATES)
    tx.copy_rows("seal_candidate", _CANDIDATE_COLUMNS, _candidate_rows(sealing, blocks))
    # Looked up by key, so a join that runs over record state first stays cheap: record state's statistics don't
    # count the rows this transaction writes, and a new dataset's first load would join each to every candidate.
    tx.execute("CREATE INDEX ON pg_temp.seal_candidate (key)")
    tx.execute("ANALYZE pg_temp.seal_candidate")
    params = {"dataset_id": sealing.dataset.id, "set_aside": SET_ASIDE}
    stamped = {**params, **tx.stamp()}
    tx.execute(_COMPARE, stamped)
    if sealing.dataset.row_field is not None:
        rows = {"row_field": sealing.dataset.row_field, "row_names": list(sealing.dataset.row_names)}
        tx.execute(_HELD_ELSEWHERE, params | rows)
    tx.execute(_NEW, params | {"is_pushed": sealing.dataset.is_pushed})
    tx.execute(_WRITE_STATE, stamped)
    tx.execute(_NOT_THERE, stamped | {"not_there": NOT_THERE})
    for deleted in tx.fetch_all(_Deleted, _SAID_DELETES, stamped):
        sealing.deleted.setdefault(deleted.version_id, []).append(deleted.key)
    tx.execute(_LEFT_OUT)
    _fix_moves(tx, blocks)
    sealing.tallies = {tally.version_id: tally for tally in tx.fetch_all(_Tally, _TALLY)}


def _has_changes(counts: Counts) -> bool:
    """Whether a version holds any change, so it is stored."""
    return counts.added + counts.changed + counts.deleted > 0


@dataclass(frozen=True)
class _Counter:
    """A partition's version counter and last read, read under its row lock."""

    id: UUID
    last_version_number: int
    last_read_at: datetime | None
    row_version: int


# Locked in id order, like the sealing locks: a slice's labels may change while it seals. `NO KEY`:
# the counter is no key, so a route start adding a delivery of the slice (its foreign key takes a
# key-share lock) never waits for a seal that waits for the start's progress row (a deadlock).
_COUNTERS = """
    SELECT id, last_version_number, last_read_at, row_version FROM fcon.partition
    WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s) ORDER BY id FOR NO KEY UPDATE
"""


def _number(tx: Transaction, sealing: _Sealing) -> None:
    """Numbers each version with changes from its slice's counter; removes each with none, and its blocks.

    Every slice of the read keeps when the read started, whether its version is stored or not: a
    read that found nothing new still read the slice through (events-and-readiness, decision 6);
    so do the slices its earlier seals sealed. A seal partway through a read keeps none (#37 review C9).
    Each version's slice takes the position its last block brought, stored or not: the slice's next
    changes-only read starts there. A read that brings none leaves the slice's as it was.
    The slices' rows are locked in one statement, in id order.
    """
    unchanged = [version.id for version in sealing.versions if not _has_changes(sealing.counts(version))]
    if unchanged:
        remove_blocks(tx, unchanged)
        tx.execute("DELETE FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s)", {"ids": unchanged})
    of_versions = {version.partition_id: version for version in sealing.versions}
    ids = list(of_versions.keys() | set(sealing.slices_read if sealing.read_through else ()))
    for partition in tx.fetch_all(_Counter, _COUNTERS, {"ids": ids}):
        values = _slice_read_at(partition, sealing.read_started_at) if sealing.read_through else {}
        version = of_versions.get(partition.id)
        if version is not None and version.position is not None:
            values["position"] = Jsonb(version.position)
        if version is not None and version.id not in unchanged:
            number = partition.last_version_number + 1
            values["last_version_number"] = number
            sealing.numbers[version.id] = number
        if values:
            tx.update(PARTITION, {"id": partition.id}, values, partition.row_version)


def _note_slices(tx: Transaction, partition_ids: Sequence[UUID], read_started_at: datetime) -> None:
    """Keeps when a read that had no version left to seal started on the slices it read, locked in id order; it never moves back."""
    for partition in tx.fetch_all(_Counter, _COUNTERS, {"ids": list(partition_ids)}):
        if values := _slice_read_at(partition, read_started_at):
            tx.update(PARTITION, {"id": partition.id}, values, partition.row_version)


def _slice_read_at(partition: _Counter, read_started_at: datetime) -> dict[str, object]:
    """The slice's new last read: the read's start, unless a read that started later was sealed first (#37 A17)."""
    if partition.last_read_at is None or partition.last_read_at < read_started_at:
        return {"last_read_at": read_started_at}
    return {}


_PROGRESS = """
    SELECT last_commit_number, last_read_at, row_version FROM fcon.dataset_progress
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s FOR UPDATE
"""


def _read_at(progress: _Progress, read_started_at: datetime) -> dict[str, object]:
    """The progress row's new last read: the read's start, unless a read that started later was sealed first."""
    if progress.last_read_at is None or progress.last_read_at < read_started_at:
        return {"last_read_at": read_started_at}
    return {}


def _note_read(tx: Transaction, dataset_id: UUID, read_started_at: datetime) -> None:
    """Keeps when a read that stored nothing started on the dataset's progress row; it never moves back."""
    progress = tx.fetch_one(_Progress, _PROGRESS, {"dataset_id": dataset_id})
    if progress is None:  # pragma: no cover - inserted at the start of the seal when absent
        raise LookupError(dataset_id)
    if values := _read_at(progress, read_started_at):
        tx.update(DATASET_PROGRESS, {"dataset_id": dataset_id}, values, progress.row_version)


@dataclass(frozen=True)
class _Closure:
    """A dataset's closure row: the time its source closed through, and its version."""

    closed_through: datetime
    row_version: int


_CLOSURE = """
    SELECT closed_through, row_version FROM fcon.dataset_closure
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s FOR UPDATE
"""


def _close(tx: Transaction, dataset_id: UUID, versions: Sequence[VersionRow], told: datetime | None) -> None:
    """Moves the dataset's closure forward to the latest time the read closed through; never back.

    The time is the latest its versions kept, or `told`, the read's own when it seals in its own
    process. Locked before the progress row, which stays the seal's last lock (webhooks decision 7).
    """
    kept = (version.closed_through for version in versions if version.closed_through is not None)
    said = max((*kept, *(() if told is None else (told,))), default=None)
    if said is None:
        return
    if tx.insert_if_absent(DATASET_CLOSURE, {"dataset_id": dataset_id, "closed_through": said}) is None:
        found = tx.fetch_one(_Closure, _CLOSURE, {"dataset_id": dataset_id})
        if found is None:  # pragma: no cover - a row is there when it was not inserted, and rows are never deleted
            raise LookupError(dataset_id)
        if said <= found.closed_through:
            return
        tx.update(DATASET_CLOSURE, {"dataset_id": dataset_id}, {"closed_through": said}, found.row_version)
    logger.info("dataset %s of tenant %s closed through %s", dataset_id, tx.tenant_id, said.isoformat())


def _commit(tx: Transaction, sealing: _Sealing) -> int | None:
    """The seal's commit number, from the dataset's progress row, which also takes the position and the read's start.

    The row's lock is the last one the seal takes and is held only until the commit, so commits
    become visible in number order (decision 6). None when no version is stored. The read's start
    is kept unless a read that started later was sealed first: it never moves back.
    """
    progress = tx.fetch_one(_Progress, _PROGRESS, {"dataset_id": sealing.dataset.id})
    if progress is None:  # pragma: no cover - inserted at the start of the seal when absent
        raise LookupError(sealing.dataset.id)
    values = _read_at(progress, sealing.read_started_at) if sealing.read_through else {}
    if sealing.numbers:
        values["last_commit_number"] = progress.last_commit_number + 1
    if sealing.position is not None:
        values["position"] = Jsonb(sealing.position)
    if values:
        tx.update(DATASET_PROGRESS, {"dataset_id": sealing.dataset.id}, values, progress.row_version)
    return progress.last_commit_number + 1 if sealing.numbers else None


def _finish(tx: Transaction, sealing: _Sealing, commit_number: int | None) -> list[SliceResult]:
    """Seals each stored version with its number, commit and counts, and gives every slice's result."""
    results: list[SliceResult] = []
    for version in sealing.versions:
        counts = sealing.counts(version)
        number = sealing.numbers.get(version.id)
        stored = number is not None
        tally = sealing.tallies.get(version.id)
        if stored:
            _sealed(tx, sealing, version, (number, commit_number))
        results.append(
            SliceResult(
                sealing.name(version),
                version.partition_id,
                version.kind,
                counts,
                number,
                commit_number if stored else None,
                version.id if stored else None,
                0 if tally is None else tally.older,
                () if tally is None else tuple(tally.unsure or ()),
            )
        )
    return results


def _sealed(tx: Transaction, sealing: _Sealing, version: VersionRow, numbers: tuple[int, int | None]) -> None:
    """Moves one version to sealed, with its number, commit number, counts and the slices it moved records from."""
    counts = sealing.counts(version)
    tally = sealing.tallies.get(version.id)
    values: Mapping[str, object] = {
        "number": numbers[0],
        "commit_number": numbers[1],
        "added": counts.added,
        "changed": counts.changed,
        "deleted": counts.deleted,
        "unchanged": counts.unchanged,
        "block_count": version.block_count,
        "moved_from_partition_ids": sorted(tally.moved_from or []) if tally else [],
        "sealed_at": cast(datetime, tx.stamp()["stamped_at"]),
        "lease_expires_at": None,
        "position": None if sealing.position is None else Jsonb(sealing.position),
        # when the read started, not when its first record came: late data is judged by it (#37 review C12)
        "read_started_at": sealing.read_started_at,
    }
    move_state(tx, version, "sealed", values)
