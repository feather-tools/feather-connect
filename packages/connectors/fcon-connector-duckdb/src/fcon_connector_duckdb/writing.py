"""The DuckDB connector's writers: upsert by key, replace a slice, append (connector-duckdb, design decisions 1 and 2).

A block is written in one transaction: its rows and the record of changes
(`fcon_connector_duckdb.change_table`) commit together or not at all. Rows go set by set, not one by
one; a row whose data DuckDB refuses comes back `refused` and the others are written
(`fcon_connector_duckdb.refusals`). A delete removes the row, or marks it in `soft_column` with the
time of the delivery, as the flow chose (`deletes`), or leaves it when the flow skips deletes. A
table written by its key can be read too (`current`): what it has now for a block's changes, before
the hub sends them. Bound through the package's `upsert`, `replace_slice` and `append` operations.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import cast

import duckdb

from fcon_connector_duckdb import change_table
from fcon_connector_duckdb.change_table import Writing
from fcon_connector_duckdb.connecting import connected
from fcon_connector_duckdb.current import rows_by_key
from fcon_connector_duckdb.errors import about_table, message
from fcon_connector_duckdb.refusals import committed, written_apart
from fcon_connector_duckdb.settings import side_settings
from fcon_connector_duckdb.statements import Sql, filled, listed, quoted
from fcon_connector_duckdb.table import Prepared, Rows, Table, key_text, prepared, rows_by_columns, table_of, waves
from fcon_connector_duckdb.values import text_of
from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome, Outcomes, Record
from fcon_sdk.connectors import Context, Deletes, Destination, RepeatSafe, WriteMode
from fcon_sdk.kit.tables import slice_columns

APPLIED = Outcome("applied")
ALREADY_CURRENT = Outcome("already_current")


class TableWriter(Destination):
    """Writes rows into a table by its key: adds a row, or changes the one already there (the `upsert` operation).

    The table needs no index on the key, but one row a key: a block fails when a key it writes has more.
    """

    write_mode: WriteMode | None = "upsert"
    repeat_safe: RepeatSafe | None = "update_by_key"

    def __init__(
        self, name: str, *, table: str, key: str, deletes: Deletes = "apply", soft_column: str = "deleted_at"
    ) -> None:
        super().__init__(name)
        self.table = table
        self.key = key
        self.deletes = deletes
        self.soft_column = soft_column

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Writes the block's changes in one transaction and answers for each: applied, already current or refused.

        Raises `Fail` when the record of changes is missing or the file may not be written, `Retry`
        for a busy file or another passing problem.
        """
        settings = side_settings(ctx)
        with connected(ctx, settings, about_table(settings, self.table)) as connection:
            change_table.require(connection, settings)
            table = table_of(connection, self.table, self.key, self._needed())
            writing = Writing(connection, settings, block, ctx.clock())
            tried = replace(writing, tried=True)
            ready, unfit = prepared(connection, table, block.changes)
            written, refused = written_apart(
                connection,
                ready,
                write=lambda taken: self._write(writing, table, taken),
                attempt=lambda taken: self._write(tried, table, taken),
            )
            self._pruned(ctx, writing)
        why = unfit | refused
        return Outcomes(
            {
                each.change_id: Outcome("refused", reason=why[each.change_id])
                if each.change_id in why
                else written[each.change_id]
                for each in block.changes
            }
        )

    def _pruned(self, ctx: Context, writing: Writing) -> None:
        """Removes old blocks from the record of changes; what stops it is only logged: the rows are written, and the next write tries again."""
        try:
            change_table.prune(writing)
        except duckdb.Error as err:
            ctx.log.warning(
                "the record of changes %s keeps old blocks: %s", writing.settings.change_table, message(err)
            )

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """`applied` when the record of changes holds the change's idempotency key, else None."""
        settings = side_settings(ctx)
        with connected(ctx, settings, about_table(settings, self.table), read_only=True) as connection:
            change_table.require(connection, settings)
            return APPLIED if change_table.held(connection, settings, [change.idem_key]) else None

    def current(self, ctx: Context, changes: Sequence[Change]) -> Mapping[str, Record | None]:
        """What the table has now for each change: the fields the change carries, or None when there is no such row.

        Only those fields, since the table may hold more than this route may show an approver; a
        field that is no column is left out. A row marked deleted is not there, where the flow has
        deletes mark rows. Changes nothing. Raises `Retry` or `Fail` for what DuckDB said.
        """
        settings = side_settings(ctx)
        keys = {change.change_id: key_text(self.key, change) for change in changes}
        with connected(ctx, settings, about_table(settings, self.table), read_only=True) as connection:
            table = table_of(connection, self.table, self.key)
            rows = dict(rows_by_key(connection, table.sql, self.key, list(dict.fromkeys(keys.values()))))
        return {change.change_id: self._carried(change, rows.get(keys[change.change_id])) for change in changes}

    def reverse(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Undoes what the block wrote, from the record of changes, in one transaction; safe to repeat.

        Raises `Fail`, changing nothing, when the record of changes no longer holds the delivery.
        """
        settings = side_settings(ctx)
        with connected(ctx, settings, about_table(settings, self.table)) as connection:
            change_table.require(connection, settings)
            writing = Writing(connection, settings, block, ctx.clock())
            committed(connection, lambda: change_table.reverse(writing))
        return Outcomes.all_applied(block)

    def _needed(self) -> tuple[str, ...]:
        """The columns the table must have beside its key: the one that marks a delete, when the flow has them marked."""
        return (self.soft_column,) if self.deletes == "soft" else ()

    def _carried(self, change: Change, row: Mapping[str, object] | None) -> Record | None:
        """The row's values of the fields the change carries, its key's alone when it carries none; None for no row, or one marked deleted."""
        if row is None or (self.deletes == "soft" and row.get(self.soft_column) is not None):
            return None
        return {name: row[name] for name in change.record or (self.key,) if name in row}

    def _write(self, writing: Writing, table: Table, changes: Sequence[Prepared]) -> dict[str, Outcome]:
        """Writes the changes in the transaction open, and gives each one's outcome."""
        self._before_rows(writing, table)
        change_table.record_block(writing, self.table)
        outcomes: dict[str, Outcome] = {}
        for wave in waves(changes):
            for rows, changed in rows_by_columns(table, [each for each in wave if each.change.op == "delete"]):
                gone = self._delete(writing, table, rows)
                outcomes |= {
                    each.change.change_id: APPLIED if each.number in gone else ALREADY_CURRENT for each in changed
                }
            for rows, changed in rows_by_columns(table, [each for each in wave if each.change.op == "upsert"]):
                outcomes |= self._upsert(writing, table, rows, changed)
        return outcomes

    def _before_rows(self, writing: Writing, table: Table) -> None:
        """What the block does before its rows: nothing for an upsert."""

    def _delete(self, writing: Writing, table: Table, rows: Rows) -> set[int]:
        """Writes deletes as the flow chose, removing the rows or marking them: the numbers of those that had a row.

        The hub sends no deletes to a destination that skips them (#146); one that comes all the
        same writes nothing.
        """
        if self.deletes == "skip":
            return set()
        there = _rows_there(writing, table, rows)
        keys = filled("{key} IN (SELECT row_key FROM ({rows}))", key=quoted(table.key), rows=rows.sql)
        if self.deletes == "apply":
            change_table.record_changes(writing, table, rows, "deleted")
            writing.connection.execute(
                filled("DELETE FROM {table} WHERE {keys}", table=table.sql, keys=keys), rows.params
            )
            return there
        change_table.record_changes(writing, table, rows, "marked")
        mark = filled(
            "UPDATE {table} SET {column} = CAST(? AS {type}) WHERE {keys}",
            table=table.sql,
            column=quoted(self.soft_column),
            type=table.types[self.soft_column],
            keys=keys,
        )
        writing.connection.execute(mark, [writing.at, *rows.params])
        return there

    def _upsert(self, writing: Writing, table: Table, rows: Rows, changes: Sequence[Prepared]) -> dict[str, Outcome]:
        """Adds or changes the rows by key, recording each as it was before; a row marked deleted is marked no longer."""
        _rows_there(writing, table, rows)
        change_table.record_changes(writing, table, rows, "changed")
        change_table.merge(writing.connection, table, rows.columns, rows.sql, rows.params)
        if self.deletes == "soft" and self.soft_column not in rows.columns:
            unmark = filled(
                "UPDATE {table} SET {column} = NULL WHERE {column} IS NOT NULL AND {key} IN (SELECT row_key FROM ({rows}))",
                table=table.sql,
                column=quoted(self.soft_column),
                key=quoted(table.key),
                rows=rows.sql,
            )
            writing.connection.execute(unmark, rows.params)
        return {each.change.change_id: APPLIED for each in changes}


def _rows_there(writing: Writing, table: Table, rows: Rows) -> set[int]:
    """The numbers of the changes whose key has a row. Raises `Fail` when a key has more than one: they can't be told apart."""
    statement = filled(
        "SELECT s.number, count(*) FROM ({rows}) AS s JOIN {table} AS t ON t.{key} = s.row_key GROUP BY s.number",
        rows=rows.sql,
        table=table.sql,
        key=quoted(table.key),
    )
    found = cast(list[tuple[int, int]], writing.connection.execute(statement, rows.params).fetchall())
    if any(copies > 1 for _, copies in found):
        raise _not_one_row(table)
    return {number for number, _ in found}


def _not_one_row(table: Table) -> Fail:
    """The refusal of a table whose key doesn't name one row."""
    return Fail(
        f"the table {table.name} has several rows, or none that can be named, for one {table.key}: "
        "a table written by its key needs one row for each"
    )


class SliceReplacer(TableWriter):
    """Makes a slice's rows in a table exactly the slice's records, leaving the other slices (the `replace_slice` operation).

    The delivery's first block removes the slice's rows, recording each one: the rows whose
    columns named as the slice's values hold those values and, for a slice with a time range,
    whose `time_column` falls in it. Then the blocks write as an upsert does. A reader can see
    the slice part written between two blocks.
    """

    write_mode: WriteMode | None = "replace_slice"

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the destination with them
        self,
        name: str,
        *,
        table: str,
        key: str,
        deletes: Deletes = "apply",
        soft_column: str = "deleted_at",
        time_column: str | None = None,
    ) -> None:
        super().__init__(name, table=table, key=key, deletes=deletes, soft_column=soft_column)
        self.time_column = time_column

    def _carried(self, change: Change, row: Mapping[str, object] | None) -> Record | None:
        """Every column of the row, None for no row or one marked deleted: the replacement writes the whole row.

        So the check before an approved replacement sees a column the replacement would clear (#202 item 13).
        """
        is_there = super()._carried(change, row) is not None
        return dict(row) if is_there and row is not None else None

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Writes the block as an upsert does, the slice's rows removed first with the delivery's first block.

        Raises `Fail` for a block that is not part of a slice's whole (complete, or a route's starting state).
        """
        if block.kind not in {"complete", "starting"}:
            raise Fail("the route must replace slices: replace_slice writes a slice's complete records")
        if block.partition.starts_at is not None and self.time_column is None:
            raise Fail("the slice has a time range: name the table's time column with time_column=")
        return super().write(ctx, block)

    def _needed(self) -> tuple[str, ...]:
        """The columns the table must have: the time column too, when the flow names one."""
        return (*super()._needed(), *(() if self.time_column is None else (self.time_column,)))

    def _before_rows(self, writing: Writing, table: Table) -> None:
        """With the delivery's first block, removes the slice's rows, recording each as it was."""
        if writing.block.block_no != 0:
            return
        condition, params = self._slice(writing.block, table)
        unnamed = filled(
            "SELECT 1 FROM {table} AS t WHERE {condition} GROUP BY t.{key} HAVING count(*) > 1 OR t.{key} IS NULL LIMIT 1",
            table=table.sql,
            condition=condition,
            key=quoted(table.key),
        )
        if writing.connection.execute(unnamed, params).fetchone() is not None:
            raise _not_one_row(table)
        change_table.record_removed(writing, table, condition, params)
        remove = filled("DELETE FROM {table} AS t WHERE {condition}", table=table.sql, condition=condition)
        writing.connection.execute(remove, params)

    def _slice(self, block: ChangeBlock, table: Table) -> tuple[Sql, list[object]]:
        """The condition that picks the slice's rows `t`, and its parameters; `TRUE` for the one slice of a dataset not split."""
        partition = block.partition
        conditions = [Sql("TRUE")]
        params: list[object] = []
        if self.time_column is not None and partition.starts_at is not None:
            column, spelled = quoted(self.time_column), table.types[self.time_column]
            within = "t.{column} >= CAST(? AS {type}) AND t.{column} < CAST(? AS {type})"
            conditions.append(filled(within, column=column, type=spelled))
            params += [text_of(partition.starts_at), text_of(partition.ends_at)]
        for name, value in slice_columns(partition).items():
            if name not in table.types:
                raise Fail(f"the table {table.name} has no column {name}, which its slices are split by")
            same = "t.{column} IS NOT DISTINCT FROM CAST(? AS {type})"
            conditions.append(filled(same, column=quoted(name), type=table.types[name]))
            params.append(text_of(value))
        return Sql(" AND ".join(conditions)), params


class Appender(TableWriter):
    """Adds a row for each record a delivery sends, never changing a row already there (the `append` operation).

    Only a change the record of changes doesn't hold is added, so a block sent again appends
    nothing twice; a delete is skipped, writing nothing (already current).
    """

    write_mode: WriteMode | None = "append"
    repeat_safe: RepeatSafe | None = "same_transaction"
    deletes: Deletes = "skip"  # the class's, so the catalog lists it too
    # Not read: a key may have many rows and nothing says which is the newest, so a change is
    # compared with the last value sent, which is the last row this route added.
    current = Destination.current

    def __init__(self, name: str, *, table: str, key: str) -> None:
        super().__init__(name, table=table, key=key, deletes="skip")

    def _upsert(self, writing: Writing, table: Table, rows: Rows, changes: Sequence[Prepared]) -> dict[str, Outcome]:
        """Appends the rows an earlier attempt of the block did not."""
        before = change_table.held(writing.connection, writing.settings, [each.change.idem_key for each in changes])
        new = [each for each in changes if each.change.idem_key not in before]
        if new:
            adding = Rows.of(table, rows.columns, new)
            insert = filled(
                "INSERT INTO {table} ({names}) SELECT {values} FROM ({rows}) AS s RETURNING {texts}",
                table=table.sql,
                names=Sql(", ".join(quoted(name) for name in rows.columns)),
                values=Sql(", ".join(f"s.v{n}" for n in range(len(rows.columns)))),
                rows=adding.sql,
                texts=listed(filled("CAST({name} AS VARCHAR)", name=quoted(name)) for name in table.types),
            )
            added_rows = writing.connection.execute(insert, adding.params).fetchall()
            change_table.record_appended(writing, table, new, [list(row) for row in added_rows])
        added = {each.change.change_id for each in new}
        return {
            each.change.change_id: APPLIED if each.change.change_id in added else ALREADY_CURRENT for each in changes
        }
