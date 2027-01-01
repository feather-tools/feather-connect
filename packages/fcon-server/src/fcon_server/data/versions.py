"""A dataset's versions: their rows, their states, their blocks, shared by reading and sealing.

Stored-versions design decisions 2 to 5 and § Tables. `reading` opens versions and writes their
blocks; `sealing` seals them; `listing` shows them. Here: what a read knows of its dataset
(`Dataset`), a version's row (`VersionRow`) and its counts, the state machine (open → sealed or
cleaned up; sealed → lost or expired, and nothing else), writing blocks set-based (ADR 0022), the
errors a command can show, and the check that marks a sealed version lost when one of its blocks is
gone, with its deliveries (`fcon_server.delivery.operating.mark_lost`). The check runs when a version
is used (issue 267, the owner's answer): the snapshot and a delivery's start call it.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from fcon_sdk.core.partitions import Scheme
from fcon_server.data.partitions import Partition
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import VERSION
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.data")

type VersionKind = Literal["complete", "changes_only", "starting"]
type VersionState = Literal["open", "sealed", "cleaned_up", "lost", "expired"]
type BlockKind = Literal["records", "keys"]
# How a read takes its slice (newest-version-wins, design decision 5; ADR 0054): a slice has one open
# read of each way. A batch read (a poll, a `Full()` read, a command), a pushed dataset's comparison,
# and an event seal's fetch by key; where the definition in force can't fetch, every read is `read`.
type Way = Literal["read", "comparison", "fetch"]

# The state machine of a version (design point 2): every other move is refused.
_MOVES: dict[str, frozenset[str]] = {
    "open": frozenset({"sealed", "cleaned_up"}),
    "sealed": frozenset({"lost", "expired"}),
}


@dataclass(frozen=True)
class Dataset:
    """What a read needs to know of a dataset, from its definition in the catalog.

    `key_field` names the field that identifies a record; `shape`, when declared, the fields its
    fingerprint covers, and `fingerprint_exclude` the fields it leaves out, which change on every
    read (#209 candidate 4); `allows_empty`, whether a complete read may empty a slice (R3.9);
    `package_version_id`, the package version whose code reads it, or None. `row_field`, for a
    dataset read from a table of slices, is the table's field, and `row_names` its rows: a key stays
    the row's that holds it while that row is in the table (#94). `is_pushed`: its reads may overlap,
    as a pushed dataset's do, and a polled one's that takes events by key beside its cursor, so its
    seals note the tickets of every answer (newest-version-wins, design decision 3; #207 decision 6).
    """

    id: UUID
    key_field: str
    scheme: Scheme = field(default_factory=Scheme)
    shape: tuple[str, ...] | None = None
    allows_empty: bool = False
    package_version_id: UUID | None = None
    row_field: str | None = None
    row_names: tuple[str, ...] = ()
    is_pushed: bool = False
    fingerprint_exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class Counts:
    """A version's counts: every record read, and how many were added, changed, deleted or unchanged."""

    records_read: int = 0
    added: int = 0
    changed: int = 0
    deleted: int = 0
    unchanged: int = 0


@dataclass(frozen=True)
class VersionRow:
    """The columns of a version's row that reading, sealing and listing use."""

    id: UUID
    partition_id: UUID
    read_id: UUID
    kind: VersionKind
    state: VersionState
    number: int | None
    commit_number: int | None
    records_read: int
    added: int
    changed: int
    deleted: int
    unchanged: int
    read_cursor: object
    position: object
    block_count: int
    records_refused: int
    read_started_at: datetime
    row_version: int
    closed_through: datetime | None = None  # the latest time the read's blocks said its source closed through
    way: Way = "read"
    list_asked: int | None = None  # a complete read's list's asked ticket, kept once its list ended (decision 7)


VERSION_COLUMNS = """
    id, partition_id, read_id, kind, state, number, commit_number, records_read, added, changed, deleted,
    unchanged, read_cursor, position, block_count, records_refused, read_started_at, row_version, closed_through, way,
    list_asked
"""


@dataclass(frozen=True)
class NewBlock:
    """A block to write: its version, number in the read, kind, rows, its Parquet bytes, and its tickets.

    `asked` is the ticket its read drew before the question this block answers, `answered` the one
    drawn in the transaction that stores it (ADR 0053); None for a block that answers no question,
    such as the deletes a seal works out.
    """

    version_id: UUID
    number: int
    kind: BlockKind
    row_count: int
    data: bytes
    asked: int | None = None
    answered: int | None = None


_DRAW = "SELECT nextval('fcon.read_ticket') AS ticket"


@dataclass(frozen=True)
class _Ticket:
    """A ticket drawn."""

    ticket: int


def draw_ticket(tx: Transaction) -> int:
    """A new ticket of the sequence `fcon.read_ticket`: later than every one drawn before, on any machine (ADR 0053)."""
    drawn = tx.fetch_one(_Ticket, _DRAW, {})
    assert drawn is not None  # noqa: S101 - nextval gives one row
    return drawn.ticket


class StateMoveError(Exception):
    """A version asked to move between two states the state machine does not join."""


class ReadInProgressError(Exception):
    """A slice already has an open read of the way; a second is refused at once (design decision 5)."""

    def __init__(
        self, slice_name: str, version_id: UUID, message: str | None = None, *, partition_id: UUID | None = None
    ) -> None:
        super().__init__(message or f'the slice "{slice_name}" is being read already: open version {version_id}')
        self.slice_name = slice_name
        self.version_id = version_id
        self.partition_id = partition_id  # the slice's, where the read that met it knows it


class OtherWayInProgressError(ReadInProgressError):
    """A read of another way holds a slice, one of the two taking no events by key: they take turns (#207).

    Only around a deployment that gave or took a dataset's webhooks or comparison. Unlike a read of
    the same way, waiting for it spends a try, so one that never ends gives a lasting failure
    (convention 19).
    """


class SliceTakenOverError(ReadInProgressError):
    """A command's read, silent past its lease, found its version cleaned up by another read: it stops.

    Newest-version-wins, design decision 5: it writes nothing more, and the person reads again.
    """

    def __init__(self, slice_name: str, version_id: UUID) -> None:
        super().__init__(slice_name, version_id, "another read took the slice over: read again")


class AskAgainRefusedError(Exception):
    """A read's seal found records it could not settle, and its polled dataset no longer takes events by key to ask again.

    A deployment took its `pushes=` and `compare=` away while the read was open (#207). Sealed, its
    position would move past the updates it left out; so the read is cleaned up and its next
    read, of the version in force, reads them again (convention 19).
    """

    def __init__(self, dataset: str) -> None:
        super().__init__(
            f"the read of {dataset} found records it could not settle, and the dataset no longer takes events"
            " by key to ask for them again: its next read reads them again"
        )
        self.dataset = dataset


class EmptySliceError(Exception):
    """A complete read returned nothing for a slice of a dataset that does not allow an empty one (R3.9).

    `held_elsewhere`: it read records, and other stores of the dataset's table hold every key (#94).
    `reason` is the message without its subject, "the read", for a caller naming the dataset.
    """

    def __init__(self, slice_name: str, *, held_elsewhere: bool = False) -> None:
        self.reason = (
            f'kept no records for the slice "{slice_name}": every key it read is another store\'s,'
            " and it would empty the slice"
            if held_elsewhere
            else f'returned no records for the slice "{slice_name}" and would empty it'
        )
        super().__init__(f"the read {self.reason}")
        self.slice_name = slice_name
        self.held_elsewhere = held_elsewhere


def move_state(tx: Transaction, version: VersionRow, to: VersionState, values: Mapping[str, object]) -> int:
    """Moves the version to the state `to` with `values`, through `tx.update` and its audit record.

    Gives the row's new version. Raises `StateMoveError` for a move the state machine does not
    allow, such as sealed → open or lost → sealed.
    """
    if to not in _MOVES.get(version.state, frozenset()):
        raise StateMoveError(f"a version cannot move from {version.state} to {to}")
    return tx.update(VERSION, {"id": version.id}, {"state": to, **values}, version.row_version)


_BLOCK_ROWS = """
    CREATE TEMPORARY TABLE IF NOT EXISTS new_block (
        tenant_id text NOT NULL, id uuid NOT NULL, version_id uuid NOT NULL, number integer NOT NULL,
        kind text NOT NULL, row_count integer NOT NULL, data bytea NOT NULL, asked bigint, answered bigint
    ) ON COMMIT DROP
"""
_WRITE_BLOCKS = """
    INSERT INTO fcon.record_block (
        tenant_id, id, created_at, created_by, version_id, number, kind, row_count, data, asked, answered
    )
    SELECT b.tenant_id, b.id, %(stamped_at)s, %(stamped_by)s, b.version_id, b.number, b.kind, b.row_count, b.data,
        b.asked, b.answered
    FROM pg_temp.new_block b WHERE b.tenant_id = %(tenant_id)s
"""


def write_blocks(tx: Transaction, blocks: Sequence[NewBlock]) -> None:
    """Writes the blocks set-based, stamped by the clock and the actor, with their tickets, and no audit record each (ADR 0022)."""
    if not blocks:
        return
    tx.execute(_BLOCK_ROWS)
    rows = [
        (new_id(), block.version_id, block.number, block.kind, block.row_count, block.data, block.asked, block.answered)
        for block in blocks
    ]
    columns = ["id", "version_id", "number", "kind", "row_count", "data", "asked", "answered"]
    tx.copy_rows("new_block", columns, rows)
    tx.execute(_WRITE_BLOCKS, tx.stamp())
    tx.execute("DELETE FROM pg_temp.new_block")


@dataclass(frozen=True)
class StoredBlock:
    """A block as stored: its id and day, version, number in the read, kind, left-out rows, bytes and tickets."""

    id: UUID
    created_at: datetime
    version_id: UUID
    number: int
    kind: BlockKind
    left_out_rows: list[int]
    data: bytes
    asked: int | None = None
    answered: int | None = None


_READ_BLOCKS = """
    SELECT id, created_at, version_id, number, kind, left_out_rows, data, asked, answered FROM fcon.record_block
    WHERE tenant_id = %(tenant_id)s AND version_id = ANY(%(version_ids)s)
    ORDER BY number, version_id, kind
"""


def stored_blocks(tx: Transaction, version_ids: Sequence[UUID]) -> list[StoredBlock]:
    """The blocks of these versions, in the order the read wrote them."""
    return tx.fetch_all(StoredBlock, _READ_BLOCKS, {"version_ids": list(version_ids)})


def remove_blocks(tx: Transaction, version_ids: Sequence[UUID]) -> None:
    """Removes every block of these versions: an open read cleaned up, or a version with no changes."""
    tx.execute(
        "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = ANY(%(version_ids)s)",
        {"version_ids": list(version_ids)},
    )


_OPEN_OF_READ = (
    "SELECT"
    + VERSION_COLUMNS
    + """FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND state = 'open'
    ORDER BY partition_id"""
)


def open_versions(tx: Transaction, read_id: UUID, *, locked: bool = False) -> list[VersionRow]:
    """The read's open versions, in partition id order; `locked` till the transaction ends, as a seal locks them."""
    query = _OPEN_OF_READ + " FOR UPDATE" if locked else _OPEN_OF_READ
    return tx.fetch_all(VersionRow, query, {"read_id": read_id})


_PARTITIONS = """
    SELECT id, dataset_id, "values", values_key, starts_at, ends_at, labels, last_version_number, row_version
    FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s)
"""


def partitions(tx: Transaction, partition_ids: Sequence[UUID]) -> list[Partition]:
    """The partitions of these ids."""
    return tx.fetch_all(Partition, _PARTITIONS, {"ids": list(partition_ids)})


_FOR_CHECK = "SELECT" + VERSION_COLUMNS + "FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE"
_BLOCKS_THERE = """
    SELECT count(*) AS count FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s
"""


@dataclass(frozen=True)
class _Count:
    """How many rows a query found."""

    count: int


def lost_reason(number: int) -> str:
    """What a lost version's deliveries say: what happened, and what to do (convention 19).

    It names no slice, so no value of a slice's name reaches anyone who sees the reason (lost-versions-at-use design decision 5).
    """
    return (
        f"version {number} is lost: its stored records are gone from the hub, as after a database restore."
        " It is not sent, and the records it changed reach this route again only when they change at the"
        " source; check with the destination's owner what it needs (runbook: A version lost)"
    )


def blocks_there(tx: Transaction, version_id: UUID) -> int:
    """How many stored blocks of the version are there, counted without a lock (design decision 1)."""
    found = tx.fetch_one(_Count, _BLOCKS_THERE, {"id": version_id})
    return 0 if found is None else found.count


def mark_if_blocks_missing(tx: Transaction, version_id: UUID) -> bool:
    """Whether every block of the version is there (its `block_count`); marks it lost, with its deliveries, when one is not.

    Locks the version's row and counts again, so a mark is never made on a stale count. A version
    already lost stays lost, and its deliveries not yet marked are marked now: a use whose
    transaction rolled back marks them again (design decision 2), and one another transaction held
    is marked at its own use. Raises `LookupError` for a version that is not there, and `StateMoveError` when
    blocks are missing from a version that is not sealed, since only a sealed version can be lost.
    """
    version = tx.fetch_one(VersionRow, _FOR_CHECK, {"id": version_id})
    if version is None:
        raise LookupError(f"no version {version_id}")
    there = blocks_there(tx, version_id)
    if there == version.block_count:
        return True
    if version.state != "lost":
        move_state(tx, version, "lost", {})
        logger.warning(
            "version %s of tenant %s marked lost: %d of its %d stored blocks are there",
            version_id,
            tx.tenant_id,
            there,
            version.block_count,
        )
    # Here, not at the top: the ledger reads versions, so it is imported once they are defined.
    from fcon_server.delivery.operating import mark_lost

    mark_lost(tx, version_id, lost_reason(version.number or 0))  # a sealed version always has its number
    return False


def check_version_blocks(store: Store, context: Context, version_id: UUID) -> bool:
    """`mark_if_blocks_missing` in a transaction of its own: for a use whose own transaction rolled back."""
    with store.transaction(context) as tx:
        return mark_if_blocks_missing(tx, version_id)
