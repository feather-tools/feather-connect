"""The record of changes in the DuckDB database: written with each block, read by `find` and `reverse` (ADR 0042; design 6).

Each change a block writes is recorded in the same transaction as the rows, by its idempotency
key (`change_ref`), with the row as it was before: a map from column to DuckDB's own text for the
value, cast back when it is restored. A slice's rows removed by a delivery's first block are
recorded as `<block key>:removed:<row key>`, and each block itself by its block key (`written`), so
a reverse knows whether the block's record is still kept. A reverse puts each row back as it was
before the block's first change of it, and marks the changes reversed, so a reverse sent again does
nothing twice. Blocks older than `KEPT_FOR` are removed whole, a few after each write. The operator creates
the table from `change_table.sql`. Called by the writers (`fcon_connector_duckdb.writing`) on their
connection; never connects itself.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

from fcon_connector_duckdb.connecting import Connection
from fcon_connector_duckdb.settings import DuckDBSettings
from fcon_connector_duckdb.statements import Sql, filled, listed, quoted, table_name
from fcon_connector_duckdb.table import Prepared, Rows, Table, table_of
from fcon_connector_duckdb.values import text_of
from fcon_sdk.changes import ChangeBlock, Fail
from fcon_sdk.kit.tables import KEPT_FOR, removed_ref

type Op = Literal["changed", "deleted", "marked"]  # what a change does to a row that is there

# The most blocks past KEPT_FOR a block's write removes, each whole: more than the one it adds, so
# the record keeps up.
PRUNED_PER_BLOCK = 2
MISSING = (
    "the record of changes {table} is missing: create it with the SQL in the package's README "
    "(fcon_connector_duckdb/change_table.sql)"
)
_COLUMNS = "(change_ref, delivery_id, block_no, change_no, target, key_column, row_key, op, before, after, written_at)"


@dataclass(frozen=True)
class Writing:
    """One block being written: its connection, the side's settings, the block and the time of the delivery.

    One only `tried`, to find the rows DuckDB refuses, is undone again, so nothing of it is recorded.
    """

    connection: Connection
    settings: DuckDBSettings
    block: ChangeBlock
    now: datetime
    tried: bool = False

    @property
    def change_table(self) -> Sql:
        """The record of changes, its name quoted."""
        return table_name(self.settings.change_table)

    @property
    def of_block(self) -> list[object]:
        """The block's delivery and number, as the record of changes keeps them."""
        return [self.block.delivery_id, self.block.block_no]

    @property
    def at(self) -> str | None:
        """The time of the delivery as text DuckDB casts to a time."""
        return text_of(self.now)


def require(connection: Connection, settings: DuckDBSettings) -> None:
    """Refuses the call when the record of changes is missing, saying how to create it (`Fail`)."""
    try:
        table_of(connection, settings.change_table, "change_ref")
    except Fail:
        raise Fail(MISSING.format(table=settings.change_table)) from None


def prune(writing: Writing) -> None:
    """Removes up to `PRUNED_PER_BLOCK` blocks written more than `KEPT_FOR` before the delivery, the oldest first, each whole.

    Called once the block is committed, on its own: of two MotherDuck deliveries that remove the same
    ones at once, DuckDB refuses one.
    """
    statement = filled(
        "DELETE FROM {changes} WHERE (delivery_id, block_no) IN (SELECT (delivery_id, block_no) FROM {changes}"
        " WHERE op = 'written' AND written_at < CAST(? AS TIMESTAMPTZ) ORDER BY written_at LIMIT ?)",
        changes=writing.change_table,
    )
    writing.connection.execute(statement, [text_of(writing.now - KEPT_FOR), PRUNED_PER_BLOCK])


def record_block(writing: Writing, target: str) -> None:
    """Records that the block was written, whatever its changes were: a reverse looks for it."""
    if writing.tried:
        return
    statement = filled(
        "INSERT INTO {changes} {columns} VALUES (?, ?, ?, 0, ?, '', '', 'written', NULL, NULL, CAST(? AS TIMESTAMPTZ))"
        " ON CONFLICT (change_ref) DO NOTHING",
        changes=writing.change_table,
        columns=Sql(_COLUMNS),
    )
    writing.connection.execute(statement, [writing.block.block_key, *writing.of_block, target, writing.at])


def record_changes(writing: Writing, table: Table, rows: Rows, op: Op) -> None:
    """Records changes about to be made to the table's rows by key, each with its row as it is now.

    A row the delivery's first block removed from its slice counts as it was before that. A change of
    a key with no row is recorded as `added`; a delete or mark of one is not recorded, as it does nothing.
    One recorded by an earlier attempt of the block keeps that record.
    """
    if writing.tried:
        return
    columns = list(table.types)
    statement = filled(
        "INSERT INTO {changes} {columns} SELECT s.change_ref, ?, ?, s.number, ?, ?, CAST(s.row_key AS VARCHAR),"
        " CASE WHEN t.{key} IS NULL AND gone.before IS NULL THEN 'added' ELSE ? END,"
        " CASE WHEN t.{key} IS NULL THEN gone.before ELSE {image} END, NULL, CAST(? AS TIMESTAMPTZ)"
        " FROM ({rows}) AS s LEFT JOIN {table} AS t ON t.{key} = s.row_key"
        " LEFT JOIN (SELECT row_key, before FROM {changes} WHERE delivery_id = ? AND op = 'removed') AS gone"
        " ON gone.row_key = CAST(s.row_key AS VARCHAR) WHERE ? = 'changed' OR t.{key} IS NOT NULL"
        " ON CONFLICT (change_ref) DO NOTHING",
        changes=writing.change_table,
        columns=Sql(_COLUMNS),
        table=table.sql,
        key=quoted(table.key),
        image=table.image(columns),
        rows=rows.sql,
    )
    params = [*writing.of_block, table.name, table.key, op, columns, writing.at, *rows.params]
    writing.connection.execute(statement, [*params, writing.block.delivery_id, op])


def record_removed(writing: Writing, table: Table, condition: Sql, params: list[object]) -> None:
    """Records the rows of a slice about to be removed, each as it is, unless an earlier attempt of the block wrote it."""
    if writing.tried:
        return
    columns = list(table.types)
    statement = filled(
        "INSERT INTO {changes} {columns} SELECT ? || CAST(t.{key} AS VARCHAR), ?, ?, 0, ?, ?, CAST(t.{key} AS VARCHAR),"
        " 'removed', {image}, NULL, CAST(? AS TIMESTAMPTZ) FROM {table} AS t WHERE {condition}"
        " AND CAST(t.{key} AS VARCHAR) NOT IN (SELECT row_key FROM {changes} WHERE delivery_id = ? AND block_no = ?)",
        changes=writing.change_table,
        columns=Sql(_COLUMNS),
        table=table.sql,
        key=quoted(table.key),
        image=table.image(columns),
        condition=condition,
    )
    given = [removed_ref(writing.block, ""), *writing.of_block, table.name, table.key, columns, writing.at]
    writing.connection.execute(statement, [*given, *params, *writing.of_block])


def record_appended(
    writing: Writing, table: Table, appended: Sequence[Prepared], added: list[list[str | None]]
) -> None:
    """Records the rows an append added, each whole as the table has it now: every column's value as text, a default's too.

    So a reverse removes these rows and never one that only looks like them.
    """
    if writing.tried:
        return
    statement = filled(
        "INSERT INTO {changes} {columns} SELECT change_ref, ?, ?, number, ?, ?, row_key, 'appended', NULL,"
        " map(CAST(? AS VARCHAR[]), texts), CAST(? AS TIMESTAMPTZ) FROM (SELECT unnest(CAST(? AS VARCHAR[])) AS"
        " change_ref, unnest(CAST(? AS INTEGER[])) AS number, unnest(CAST(? AS VARCHAR[])) AS row_key,"
        " unnest(CAST(? AS VARCHAR[][])) AS texts)",
        changes=writing.change_table,
        columns=Sql(_COLUMNS),
    )
    given = [*writing.of_block, table.name, table.key, list(table.types), writing.at]
    lists = [
        [each.change.idem_key for each in appended],
        [each.number for each in appended],
        [each.row_key for each in appended],
        added,
    ]
    writing.connection.execute(statement, [*given, *lists])


def held(connection: Connection, settings: DuckDBSettings, change_refs: list[str]) -> set[str]:
    """Those of the changes, by their reference, that the record of changes holds."""
    statement = filled(
        "SELECT change_ref FROM {changes} WHERE change_ref IN (SELECT unnest(CAST(? AS VARCHAR[])))",
        changes=table_name(settings.change_table),
    )
    return {cast(str, row[0]) for row in connection.execute(statement, [change_refs]).fetchall()}


def reverse(writing: Writing) -> None:
    """Undoes the block's recorded changes not yet reversed, and marks them reversed.

    Raises `Fail`, changing nothing, when the block has changes, or is a slice's first and removed its
    rows, and was written more than `KEPT_FOR` ago, whether or not a later write has removed its record yet.
    """
    block, connection = writing.block, writing.connection
    clears_slice = block.block_no == 0 and block.kind in {"complete", "starting"}
    if (block.changes or clears_slice) and not _kept(writing):
        raise Fail(f"the record of changes no longer holds delivery {block.delivery_id}")
    statement = filled("SELECT DISTINCT target, key_column FROM {open}", open=_open(writing, "op <> 'written'"))
    for target, key in cast(list[tuple[str, str]], connection.execute(statement, writing.of_block).fetchall()):
        table = table_of(connection, target, key)
        _remove_appended(writing, table)
        _put_back(writing, table)
    marked = filled(
        "UPDATE {changes} SET reversed_at = CAST(? AS TIMESTAMPTZ)"
        " WHERE delivery_id = ? AND block_no = ? AND reversed_at IS NULL",
        changes=writing.change_table,
    )
    connection.execute(marked, [writing.at, *writing.of_block])


def _kept(writing: Writing) -> bool:
    """Whether the record of changes holds the block, written no more than `KEPT_FOR` ago."""
    statement = filled(
        "SELECT 1 FROM {changes} WHERE change_ref = ? AND written_at >= CAST(? AS TIMESTAMPTZ)",
        changes=writing.change_table,
    )
    given = [writing.block.block_key, text_of(writing.now - KEPT_FOR)]
    return writing.connection.execute(statement, given).fetchone() is not None


def _open(writing: Writing, condition: str) -> Sql:
    """The block's changes not yet reversed that meet the condition, as a subquery; its parameters are `of_block`."""
    return filled(
        "(SELECT * FROM {changes} WHERE delivery_id = ? AND block_no = ? AND reversed_at IS NULL AND {condition})",
        changes=writing.change_table,
        condition=Sql(condition),
    )


def _names(writing: Writing, image: Literal["before", "after"]) -> list[tuple[str, ...]]:
    """The sets of columns the block's open changes keep an image of, each once."""
    statement = filled(
        "SELECT DISTINCT map_keys({image}) FROM {open} WHERE {image} IS NOT NULL",
        image=Sql(image),
        open=_open(writing, "TRUE"),
    )
    found = writing.connection.execute(statement, writing.of_block).fetchall()
    return [tuple(cast(list[str], names)) for (names,) in found]


def _put_back(writing: Writing, table: Table) -> None:
    """Gives each row the block changed what it held before the block's first change of it; removes one the block added."""
    first = filled(
        "(SELECT row_key, before FROM {open} QUALIFY row_number() OVER (PARTITION BY row_key ORDER BY written_at, change_no) = 1)",
        open=_open(writing, "op NOT IN ('written', 'appended')"),
    )
    pieces: Mapping[str, Sql] = {
        "table": table.sql,
        "key": quoted(table.key),
        "key_type": table.key_type,
        "first": first,
    }
    added = filled(
        "DELETE FROM {table} WHERE {key} IN (SELECT CAST(row_key AS {key_type}) FROM {first} WHERE before IS NULL)",
        **pieces,
    )
    writing.connection.execute(added, writing.of_block)
    for names in _names(writing, "before"):
        columns = [name for name in names if name in table.types]  # one dropped since can't be put back
        values = listed(
            filled("CAST(before[?] AS {type}) AS v{n}", type=table.types[name], n=Sql(str(n)))
            for n, name in enumerate(columns)
        )
        was = filled(
            "SELECT CAST(row_key AS {key_type}) AS row_key, {values} FROM {first}"
            " WHERE map_keys(before) = CAST(? AS VARCHAR[])",
            values=values,
            **pieces,
        )
        merge(writing.connection, table, columns, was, [*columns, *writing.of_block, list(names)])


def _remove_appended(writing: Writing, table: Table) -> None:
    """Removes one row for each row the block appended: of rows with the same values, as many as it added.

    Raises `Fail` for a table with a column named rowid, which hides the row's own identity DuckDB removes it by.
    """
    names_found = _names(writing, "after")
    if names_found and "rowid" in {name.lower() for name in table.types}:
        raise Fail(
            f"the table {table.name} has a column named rowid, so the rows the delivery appended can't be told apart"
        )
    for names in names_found:
        columns = [name for name in names if name in table.types]
        if columns != list(names):
            raise Fail(f"the table {table.name} no longer has every column the delivery wrote, so it can't be reversed")
        statement = filled(
            "DELETE FROM {table} WHERE rowid IN (SELECT there.id FROM (SELECT id, was, row_number() OVER"
            " (PARTITION BY was) AS copy FROM (SELECT t.rowid AS id, {image} AS was FROM {table} AS t)) AS there"
            " JOIN (SELECT after, row_number() OVER (PARTITION BY after) AS copy FROM {open} WHERE map_keys(after) ="
            " CAST(? AS VARCHAR[])) AS added ON there.was = added.after AND there.copy = added.copy)",
            table=table.sql,
            image=table.image(columns),
            open=_open(writing, "op = 'appended'"),
        )
        writing.connection.execute(statement, [columns, *writing.of_block, columns])


def merge(connection: Connection, table: Table, columns: Sequence[str], rows: Sql, params: list[object]) -> None:
    """Adds or changes the table's rows by key: `rows` gives `row_key` and a value `v<n>` for each column.

    Only the columns that change in one of the rows are set, never the key: of a row that another table's
    foreign key names, DuckDB refuses to set one with an index, or a list, even to what it holds.
    """
    names = [quoted(name) for name in columns]
    pieces: Mapping[str, Sql] = {"table": table.sql, "rows": rows, "key": quoted(table.key)}
    differs = listed(
        filled("coalesce(bool_or(t.{name} IS DISTINCT FROM s.v{n}), false)", name=name, n=Sql(str(n)))
        for n, name in enumerate(names)
    )
    look = filled(
        "SELECT {differs} FROM {table} AS t JOIN ({rows}) AS s ON t.{key} = s.row_key", differs=differs, **pieces
    )
    changing = connection.execute(look, params).fetchall()[0] if columns else ()
    sets = [
        filled("{name} = s.v{n}", name=name, n=Sql(str(n)))
        for n, (name, changes) in enumerate(zip(names, changing, strict=True))
        if changes and columns[n] != table.key
    ]
    statement = filled(
        "MERGE INTO {table} AS t USING ({rows}) AS s ON t.{key} = s.row_key WHEN MATCHED THEN {change}"
        " WHEN NOT MATCHED THEN INSERT ({names}) VALUES ({values})",
        change=filled("UPDATE SET {sets}", sets=listed(sets)) if sets else Sql("DO NOTHING"),
        names=listed(names),
        values=listed(Sql(f"s.v{n}") for n in range(len(names))),
        **pieces,
    )
    connection.execute(statement, params)
