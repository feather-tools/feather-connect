"""The record of changes in the operator's database: written with each block, read by `find` and `reverse` (ADR 0042; design 7).

Each change a block writes is recorded in the same transaction as the rows, by its idempotency key
(`change_ref`): the table, the row's key, what was done and the row as it was before. A slice's
rows removed by a delivery's first block are recorded as `<block key>:removed:<row key>`, and
each block itself by its block key (`written`), so a reverse knows whether the block's record is
still kept. A reverse undoes a block's changes, the last written first, and marks them reversed,
so a reverse sent again does nothing twice. Blocks older than `KEPT_FOR` are removed whole as
writes go on, at most `PRUNED_PER_BLOCK` a block, so a reverse finds a block whole or not at all.
The operator creates the table from `change_table.sql`. Called by the writers
(`fcon_connector_postgres.writing`) on their connection; never connects itself.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

from psycopg import sql
from psycopg.types.json import Jsonb

from fcon_connector_postgres.connecting import Connection, identifier
from fcon_connector_postgres.settings import PostgresSettings
from fcon_sdk.changes import ChangeBlock, Fail
from fcon_sdk.kit.tables import KEPT_FOR, removed_ref

type Op = Literal["written", "added", "changed", "deleted", "marked", "appended", "removed"]
type Row = Mapping[str, object]  # a table's row, as `to_jsonb` gives it

# The most blocks past KEPT_FOR a block's write removes, each whole: more than the one it adds, so
# the record keeps up, and each no bigger than one transaction already wrote (design 7).
PRUNED_PER_BLOCK = 2
MISSING = (
    "the record of changes {table} is missing: create it with the SQL in the package's README "
    "(fcon_connector_postgres/change_table.sql)"
)


@dataclass(frozen=True)
class Writing:
    """One block being written: its connection, the side's settings, the block and the time of the delivery."""

    connection: Connection
    settings: PostgresSettings
    block: ChangeBlock
    now: datetime

    @property
    def change_table(self) -> sql.Identifier:
        """The record of changes, its name quoted."""
        return identifier(self.settings.change_table)


@dataclass(frozen=True)
class Recorded:
    """One change to record: its reference, the table and the row's key, what was done, the row before and after."""

    change_ref: str
    target: str
    row_key: Mapping[str, str]
    op: Op
    before: Row | None = None
    after: Row | None = None


def require(connection: Connection, settings: PostgresSettings) -> None:
    """Refuses the call when the record of changes is missing, saying how to create it (`Fail`)."""
    name = identifier(settings.change_table).as_string(connection)
    found = cast(tuple[object], connection.execute("SELECT to_regclass(%s)", (name,)).fetchone())
    if found[0] is None:
        raise Fail(MISSING.format(table=settings.change_table))


def prune(writing: Writing) -> None:
    """Removes up to `PRUNED_PER_BLOCK` blocks written more than `KEPT_FOR` before the delivery, the oldest first, each whole.

    A block goes with its `written` record, so a reverse finds it whole or not at all. A block
    another transaction holds (a reverse, or another write's prune) is skipped, never waited on.
    """
    statement = sql.SQL(
        "WITH pruned AS (SELECT delivery_id, block_no FROM {table} WHERE op = 'written' AND written_at < %s"
        " ORDER BY written_at LIMIT %s FOR UPDATE SKIP LOCKED)"
        " DELETE FROM {table} AS c USING pruned WHERE (c.delivery_id, c.block_no) = (pruned.delivery_id, pruned.block_no)"
    ).format(table=writing.change_table)
    writing.connection.execute(statement, (writing.now - KEPT_FOR, PRUNED_PER_BLOCK))


def record(writing: Writing, change: Recorded) -> bool:
    """Records a change of the block; false when it was recorded already, by an earlier attempt of the block."""
    statement = sql.SQL(
        "INSERT INTO {} (change_ref, delivery_id, block_no, target, row_key, op, before, after, written_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (change_ref) DO NOTHING RETURNING change_ref"
    ).format(writing.change_table)
    block = writing.block
    values = (change.change_ref, block.delivery_id, block.block_no, change.target, Jsonb(change.row_key), change.op)
    images = tuple(None if image is None else Jsonb(image) for image in (change.before, change.after))
    return writing.connection.execute(statement, (*values, *images, writing.now)).fetchone() is not None


def set_after(writing: Writing, change_ref: str, after: Row) -> None:
    """Keeps the row an append added with its change, so a reverse removes that row only."""
    statement = sql.SQL("UPDATE {} SET after = %s WHERE change_ref = %s").format(writing.change_table)
    writing.connection.execute(statement, (Jsonb(after), change_ref))


def record_block(writing: Writing, target: str) -> None:
    """Records that the block was written, whatever its changes were: a reverse looks for it."""
    record(writing, Recorded(writing.block.block_key, target, {}, "written"))


def removed_row(writing: Writing, row_key: str) -> Row | None:
    """The row as it was before the delivery's first block removed it from its slice, or None."""
    statement = sql.SQL("SELECT before FROM {} WHERE change_ref = %s").format(writing.change_table)
    found = writing.connection.execute(statement, (removed_ref(writing.block, row_key),)).fetchone()
    return None if found is None else cast(Row, found[0])


def holds(connection: Connection, settings: PostgresSettings, change_ref: str) -> bool:
    """Whether the record of changes holds the change of that reference."""
    statement = sql.SQL("SELECT 1 FROM {} WHERE change_ref = %s").format(identifier(settings.change_table))
    return connection.execute(statement, (change_ref,)).fetchone() is not None


type _UndoRow = tuple[str, str, dict[str, str], dict[str, object] | None, dict[str, object] | None]


@dataclass(frozen=True)
class _Undo:
    """A recorded change still to undo: its reference, table, row key, and the row before and after."""

    change_ref: str
    target: str
    row_key: dict[str, str]
    before: dict[str, object] | None
    after: dict[str, object] | None


def reverse(writing: Writing) -> None:
    """Undoes the block's recorded changes not yet reversed, the last written first, and marks them reversed.

    A row is put back as it was before, upserted by its recorded key column, or removed when the
    change added it.
    Raises `Fail`, changing nothing, when the block has changes, or is a slice's first and removed
    its rows, and the record of changes no longer holds the block: it was written more than
    `KEPT_FOR` ago, whether or not a prune has removed it yet.
    """
    block = writing.block
    clears_slice = block.block_no == 0 and block.kind in {"complete", "starting"}
    if (block.changes or clears_slice) and not _hold(writing):
        raise Fail(f"the record of changes no longer holds delivery {block.delivery_id}")
    marked = sql.SQL("UPDATE {} SET reversed_at = %s WHERE change_ref = %s").format(writing.change_table)
    for undo in _to_undo(writing):
        _undo(writing.connection, undo)
        writing.connection.execute(marked, (writing.now, undo.change_ref))


def _hold(writing: Writing) -> bool:
    """Whether the record of changes holds the block, written no more than `KEPT_FOR` ago, keeping it from a prune until the reverse commits."""
    statement = sql.SQL("SELECT 1 FROM {} WHERE change_ref = %s AND written_at >= %s FOR SHARE").format(
        writing.change_table
    )
    given = (writing.block.block_key, writing.now - KEPT_FOR)
    return writing.connection.execute(statement, given).fetchone() is not None


def _to_undo(writing: Writing) -> list[_Undo]:
    """The block's changes not yet reversed, the last written first, locked until the reverse commits."""
    statement = sql.SQL(
        "SELECT change_ref, target, row_key, before, after FROM {} WHERE delivery_id = %s AND block_no = %s"
        " AND op <> 'written' AND reversed_at IS NULL ORDER BY change_no DESC FOR UPDATE"
    ).format(writing.change_table)
    rows = writing.connection.execute(statement, (writing.block.delivery_id, writing.block.block_no)).fetchall()
    return [_Undo(*cast(_UndoRow, row)) for row in rows]


def _undo(connection: Connection, undo: _Undo) -> None:
    """Puts one row back as it was before its change, or removes the row the change added."""
    table = identifier(undo.target)
    [(column, value)] = undo.row_key.items()
    if undo.before is not None:
        _put_back(connection, table, undo.before, column)
    elif undo.after is not None:  # an appended row: remove that one row, not the others of its key
        statement = sql.SQL(
            "DELETE FROM {table} WHERE ctid = (SELECT ctid FROM {table} AS r WHERE r.{column} = %s"
            " AND to_jsonb(r) = %s LIMIT 1)"
        ).format(table=table, column=sql.Identifier(column))
        connection.execute(statement, (value, Jsonb(undo.after)))
    else:
        statement = sql.SQL("DELETE FROM {} AS r WHERE r.{} = %s").format(table, sql.Identifier(column))
        connection.execute(statement, (value,))


def _put_back(connection: Connection, table: sql.Identifier, before: Mapping[str, object], key: str) -> None:
    """Writes the row as it was, by its key, each column typed as the table has it."""
    columns = sql.SQL(", ").join(map(sql.Identifier, before))
    updates = sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name)) for name in before)
    statement = sql.SQL(
        "INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE SELECT {columns}"
        " FROM jsonb_populate_record(NULL::{table}, %s) ON CONFLICT ({key}) DO UPDATE SET {updates}"
    ).format(table=table, columns=columns, key=sql.Identifier(key), updates=updates)
    connection.execute(statement, (Jsonb(before),))
