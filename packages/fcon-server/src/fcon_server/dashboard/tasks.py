"""A task: its attempts and the keys of the records it read or wrote (R7.4, Q3 A; basic-dashboard, decision 3).

A read task's keys are those of the versions it read (their `read_id` is the task's id): a
complete read's key lists, which hold every key read, else the records it stored; a deliver
task's, the source keys of its delivery's answer blocks, the latest answer of each block. Only the key column is decoded, one block at a time, never a record's values. A page
of keys ends at a `Position`: the block and the row the next page starts from.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from fcon_sdk.core.keys import record_key
from fcon_server.dashboard.runs import RunRow, TaskRow, run_row, task_row
from fcon_server.data.blocks import decode_column
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

KEYS_PAGE = 50  # record keys a page shows
MOST_DIGITS = 20  # a position longer than this is not one the pages wrote


@dataclass(frozen=True)
class AttemptRow:
    """One attempt of a task: when it started and ended, how it ended, and its error's class and message."""

    attempt: int
    started_at: datetime
    ended_at: datetime
    outcome: str
    error_class: str | None
    error_message: str | None

    @property
    def took(self) -> timedelta:
        """How long the attempt took."""
        return self.ended_at - self.started_at


@dataclass(frozen=True)
class TaskDetail:
    """A task of a run, the run it is of, and its attempts in the order they ran."""

    run: RunRow
    task: TaskRow
    attempts: tuple[AttemptRow, ...]


@dataclass(frozen=True)
class Position:
    """Where a page of keys starts: the block, counted from 0 in the task's order, and the row in it."""

    block: int
    row: int

    def text(self) -> str:
        """The position as it goes in an address."""
        return f"{self.block}.{self.row}"


def parse_position(text: str | None) -> Position:
    """The position written as `text` by `Position.text`; the first one for none or one that does not read back."""
    block, _, row = (text or "").partition(".")
    if not (block.isascii() and row.isascii() and block.isdigit() and row.isdigit() and len(text or "") <= MOST_DIGITS):
        return Position(0, 0)
    return Position(int(block), int(row))


@dataclass(frozen=True)
class KeysPage:
    """A page of record keys, and where the next starts; None when there is none."""

    keys: tuple[str, ...]
    next: Position | None


_ATTEMPTS = """
    SELECT attempt, started_at, ended_at, outcome, error_class, error_message FROM fcon.task_attempt
    WHERE tenant_id = %(tenant_id)s AND task_id = %(task_id)s ORDER BY attempt
"""


def task_of_run(tx: Transaction, run_id: UUID, task_id: UUID) -> tuple[RunRow, TaskRow]:
    """The run and its task; raises `NotFoundError` when either is not the caller's tenant's, or the task not the run's."""
    run = run_row(tx, run_id)
    task = task_row(tx, task_id)
    if task.run_id != run.id:
        raise NotFoundError
    return run, task


def task_detail(store: Store, caller: Caller, run_id: UUID, task_id: UUID) -> TaskDetail:
    """The task `task_id` of the run `run_id`, with its attempts; raises `NotFoundError` as `task_of_run`."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        run, task = task_of_run(tx, run_id, task_id)
        attempts = tx.fetch_all(AttemptRow, _ATTEMPTS, {"task_id": task_id})
    return TaskDetail(run, task, tuple(attempts))


@dataclass(frozen=True)
class _Block:
    """A block of keys to read: its table's id and when it was written, and the column its keys are in."""

    id: UUID
    key_field: str


# A complete read's key-list blocks hold every key it read, changed or not; a read of changes only
# keeps the records that changed. So a version with key-list blocks gives those, else its records.
_READ_BLOCKS = """
    SELECT b.id, CASE b.kind WHEN 'keys' THEN 'key' ELSE d.definition ->> 'key' END AS key_field
    FROM fcon.version v
    JOIN fcon.record_block b ON b.tenant_id = %(tenant_id)s AND b.version_id = v.id AND b.row_count > 0
        AND b.kind = CASE WHEN EXISTS (
            SELECT FROM fcon.record_block k WHERE k.tenant_id = %(tenant_id)s AND k.version_id = v.id AND k.kind = 'keys'
        ) THEN 'keys' ELSE 'records' END
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = v.dataset_id
    JOIN fcon.package_version pv ON pv.tenant_id = %(tenant_id)s AND pv.package = e.package
        AND pv.version = %(package_version)s
    JOIN fcon.catalog_definition d ON d.tenant_id = %(tenant_id)s AND d.package_version_id = pv.id
        AND d.entry_id = e.id
    WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(task_id)s
    ORDER BY v.created_at, v.id, b.number
"""

_ANSWER_BLOCKS = """
    SELECT DISTINCT ON (a.block_number) a.id, 'key' AS key_field
    FROM fcon.delivery_answer a
    WHERE a.tenant_id = %(tenant_id)s AND a.delivery_id = %(delivery_id)s AND a.row_count > 0
    ORDER BY a.block_number, a.created_at DESC, a.id DESC
"""


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_RECORD_DATA = "SELECT data FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_ANSWER_DATA = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Kind:
    """A task's kind, version and delivery: what says where its keys are."""

    kind: str
    package_version: str
    delivery_id: UUID | None


_TASK_KIND = """
    SELECT kind, package_version, delivery_id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(task_id)s AND run_id = %(run_id)s
"""


def _keys_in(tx: Transaction, block: _Block, *, answers: bool) -> list[str]:
    """The keys of one block, in its order, reading only the key column."""
    data = tx.fetch_one(_Data, _ANSWER_DATA if answers else _RECORD_DATA, {"id": block.id})
    if data is None:  # pragma: no cover - a block listed in this transaction is there
        return []
    return [
        record_key({block.key_field: value}, block.key_field) for value in decode_column(data.data, block.key_field)
    ]


def _blocks(tx: Transaction, task_id: UUID, task: _Kind) -> list[_Block]:
    """The blocks holding the task's keys, in its order: a read's record blocks, a delivery's answers, else none."""
    if task.kind == "read":
        return tx.fetch_all(_Block, _READ_BLOCKS, {"task_id": task_id, "package_version": task.package_version})
    if task.kind == "deliver":
        return tx.fetch_all(_Block, _ANSWER_BLOCKS, {"delivery_id": task.delivery_id})
    return []


def record_keys(store: Store, caller: Caller, run_id: UUID, task_id: UUID, start: Position) -> KeysPage:
    """A page of the keys the task read (a read) or sent (a delivery), from `start`; none for a plan or a seal.

    Raises `NotFoundError` as `task_of_run`.
    """
    require(store, caller, Action.SEE_RUNS)
    found: list[tuple[Position, str]] = []
    with store.transaction(caller.context) as tx:
        task = tx.fetch_one(_Kind, _TASK_KIND, {"task_id": task_id, "run_id": run_id})
        if task is None:
            raise NotFoundError
        blocks = _blocks(tx, task_id, task)
        block, row = start.block, start.row
        while block < len(blocks) and len(found) <= KEYS_PAGE:
            keys = _keys_in(tx, blocks[block], answers=task.kind == "deliver")
            found.extend((Position(block, index), key) for index, key in enumerate(keys) if index >= row)
            block, row = block + 1, 0
    following = found[KEYS_PAGE][0] if len(found) > KEYS_PAGE else None
    return KeysPage(tuple(key for _, key in found[:KEYS_PAGE]), following)
