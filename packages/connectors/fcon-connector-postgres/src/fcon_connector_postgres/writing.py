"""The Postgres connector's writers: upsert by key, replace a slice, append (connector-postgres, design 3 and 4).

A block is written on the write side in one transaction: its rows and the record of changes
(`fcon_connector_postgres.change_table`) commit together or not at all. Each row is written in a
savepoint, so a row Postgres refuses for its data comes back `refused` with Postgres's message
and the block's other rows are written. A delete removes the row, or marks it in `soft_column`
with the time of the delivery, as the flow chose (`deletes`), or leaves it when the flow skips
deletes. A table written by its key can be read too (`current`): what it has now for a block's
changes, before the hub sends them. Every table and column is a quoted identifier, every value a
parameter (Threats).
Bound through the package's `upsert`, `replace_slice` and `append` operations.
"""

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from typing import cast

import psycopg
from psycopg import sql

from fcon_connector_postgres import change_table
from fcon_connector_postgres.change_table import Recorded, Row, Writing
from fcon_connector_postgres.connecting import connected, identifier, side_settings
from fcon_connector_postgres.current import rows_now
from fcon_connector_postgres.errors import Where, message
from fcon_connector_postgres.values import written
from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome, Outcomes, Record
from fcon_sdk.connectors import Context, Deletes, Destination, RepeatSafe, WriteMode
from fcon_sdk.kit.tables import removed_ref, slice_columns


class TableWriter(Destination):
    """Writes rows into a table by its key: adds a row, or changes the one already there (the `upsert` operation).

    The key needs a unique index on the table; without one the block fails, saying so.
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

        Raises `Fail` when the record of changes is missing or the side may not write, `Retry`
        for a passing problem.
        """
        with self._writing(ctx, block) as writing:
            self._before_rows(writing)
            change_table.record_block(writing, self.table)
            return Outcomes({change.change_id: self._row(writing, change) for change in block.changes})

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """`applied` when the record of changes holds the change's idempotency key, else None."""
        settings = side_settings(ctx)
        with connected(ctx, Where("write", settings, self.table, self.key)) as connection:
            change_table.require(connection, settings)
            return Outcome("applied") if change_table.holds(connection, settings, change.idem_key) else None

    def current(self, ctx: Context, changes: Sequence[Change]) -> Mapping[str, Record | None]:
        """What the table has now for each change: the fields the change carries, or None when there is no such row.

        Only those fields, since the table may hold more than this route may show an approver; a
        field that is no column is left out. A row marked deleted is not there, where the flow has
        deletes mark rows. Changes nothing. Raises `Retry` or `Fail` for what Postgres said.
        """
        with connected(ctx, Where("write", side_settings(ctx), self.table, self.key)) as connection:
            rows = rows_now(connection, self.table, self.key, [self._key_of(change) for change in changes])
        return {change.change_id: self._carried(change, rows.get(self._key_of(change))) for change in changes}

    def _carried(self, change: Change, row: Mapping[str, object] | None) -> Record | None:
        """The row's values of the fields the change carries, its key's alone when it carries none; None for no row, or one marked deleted."""
        if row is None or (self.deletes == "soft" and row.get(self.soft_column) is not None):
            return None
        return {name: row[name] for name in change.record or (self.key,) if name in row}

    def reverse(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Undoes what the block wrote, from the record of changes, in one transaction; safe to repeat.

        Raises `Fail`, changing nothing, when the record of changes no longer holds the delivery.
        """
        with self._writing(ctx, block) as writing:
            change_table.reverse(writing)
        return Outcomes.all_applied(block)

    @contextmanager
    def _writing(self, ctx: Context, block: ChangeBlock) -> Generator[Writing]:
        """The block's transaction on the write side, once the record of changes is there, pruned past 30 days."""
        settings = side_settings(ctx)
        with connected(ctx, Where("write", settings, self.table, self.key)) as connection:
            change_table.require(connection, settings)
            writing = Writing(connection, settings, block, ctx.clock())
            change_table.prune(writing)
            yield writing

    def _before_rows(self, writing: Writing) -> None:
        """What the block does before its rows: nothing for an upsert."""

    def _row(self, writing: Writing, change: Change) -> Outcome:
        """Writes one change in a savepoint; a row Postgres refuses for its data is refused with Postgres's message.

        Its data is refused when it breaks a constraint, Postgres cannot read a value, or a value's
        type is one its column cannot take (a boolean for a number).
        """
        try:
            with writing.connection.transaction():
                return self._change(writing, change)
        except (psycopg.IntegrityError, psycopg.DataError, psycopg.errors.DatatypeMismatch) as err:
            return Outcome("refused", reason=message(err))

    def _delete(self, writing: Writing, change: Change) -> Outcome:
        """Writes a delete as the flow chose: removes the row, marks it, or leaves it (already current).

        The hub sends no deletes to a destination that skips them (#146); one that comes all the
        same is answered here, writing nothing.
        """
        if self.deletes == "skip":
            return Outcome("already_current")
        return self._mark(writing, change) if self.deletes == "soft" else self._remove(writing, change)

    def _change(self, writing: Writing, change: Change) -> Outcome:
        """Upserts the change's row, or deletes it as the flow chose, recording what it was before."""
        if change.op == "delete":
            return self._delete(writing, change)
        key = self._key_of(change)
        before = self._before(writing, key)
        self._upsert(writing, cast(Record, change.record))
        self._record(writing, change, "changed" if before else "added", before)
        return Outcome("applied")

    def _key_of(self, change: Change) -> str:
        """The change's row key as text: the record's key column, else the key the hub gave it."""
        record = change.record or {}
        return str(record[self.key]) if self.key in record else change.key

    def _before(self, writing: Writing, key: str) -> Row | None:
        """The row of that key as it is, locked until the block commits; None when there is none."""
        statement = sql.SQL("SELECT to_jsonb(r) FROM {} AS r WHERE r.{} = %s FOR UPDATE").format(
            identifier(self.table), sql.Identifier(self.key)
        )
        found = writing.connection.execute(statement, (key,)).fetchone()
        return None if found is None else cast(Row, found[0])

    def _upsert(self, writing: Writing, record: Record) -> None:
        """Adds the record's row, or changes the row of its key; a row marked deleted is marked no longer.

        Where deletes mark rows, a record that comes back (re-created at the source) clears
        `soft_column`, unless it sets that column itself. Its reverse puts the mark back, as it
        puts back the whole row as it was.
        """
        updates = [sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name)) for name in record]
        if self.deletes == "soft" and self.soft_column not in record:
            updates.append(sql.SQL("{} = NULL").format(sql.Identifier(self.soft_column)))
        statement = sql.SQL("{} ON CONFLICT ({}) DO UPDATE SET {}").format(
            _insert(self.table, record), sql.Identifier(self.key), sql.SQL(", ").join(updates)
        )
        writing.connection.execute(statement, [written(value) for value in record.values()])

    def _remove(self, writing: Writing, change: Change) -> Outcome:
        """Removes the row of the change's key; already current when there is none."""
        statement = sql.SQL("DELETE FROM {} AS r WHERE r.{} = %s RETURNING to_jsonb(r)").format(
            identifier(self.table), sql.Identifier(self.key)
        )
        found = writing.connection.execute(statement, (self._key_of(change),)).fetchone()
        if found is None:
            return Outcome("already_current")
        self._record(writing, change, "deleted", cast(Row, found[0]))
        return Outcome("applied")

    def _mark(self, writing: Writing, change: Change) -> Outcome:
        """Marks the row of the change's key with the time of the delivery in `soft_column`; already current when there is none."""
        key = self._key_of(change)
        before = self._before(writing, key)
        if before is None:
            return Outcome("already_current")
        statement = sql.SQL("UPDATE {} SET {} = %s WHERE {} = %s").format(
            identifier(self.table), sql.Identifier(self.soft_column), sql.Identifier(self.key)
        )
        writing.connection.execute(statement, (writing.now, key))
        self._record(writing, change, "marked", before)
        return Outcome("applied")

    def _record(self, writing: Writing, change: Change, op: change_table.Op, before: Row | None) -> None:
        """Records the change, by its idempotency key, with its row as it was."""
        recorded = Recorded(change.idem_key, self.table, {self.key: self._key_of(change)}, op, before)
        change_table.record(writing, recorded)


def _insert(table: str, record: Record) -> sql.Composed:
    """The INSERT of the record's row into the table, its values as parameters."""
    return sql.SQL("INSERT INTO {} AS r ({}) VALUES ({})").format(
        identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, record)),
        sql.SQL(", ").join(sql.Placeholder() * len(record)),
    )


class SliceReplacer(TableWriter):
    """Makes a slice's rows in a table exactly the slice's records, leaving the other slices (the `replace_slice` operation).

    The delivery's first block removes the slice's rows, recording each one: the rows whose
    columns named as the slice's values hold those values and, for a slice with a time range,
    whose `time_column` falls in it. Then the blocks write as an upsert does. A reader can see
    the slice part written while the delivery runs (the spec's Purpose).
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

    def _before_rows(self, writing: Writing) -> None:
        """Refuses a block that is not part of a slice's whole (complete, or a route's starting state); with the delivery's first block, removes the slice's rows."""
        if writing.block.kind not in {"complete", "starting"}:
            raise Fail("the route must replace slices: replace_slice writes a slice's complete records")
        if writing.block.block_no == 0:
            self._remove_slice(writing)

    def _remove_slice(self, writing: Writing) -> None:
        """Removes the slice's rows, recording each as it was, by its key as text as `_key_of` spells a change's."""
        conditions, params = self._slice(writing.block)
        statement = sql.SQL("DELETE FROM {} AS r WHERE {} RETURNING r.{}, to_jsonb(r)").format(
            identifier(self.table), sql.SQL(" AND ").join(conditions), sql.Identifier(self.key)
        )
        for value, before in writing.connection.execute(statement, params).fetchall():
            key = str(value)
            ref = removed_ref(writing.block, key)
            recorded = Recorded(ref, self.table, {self.key: key}, "removed", cast(Row, before))
            change_table.record(writing, recorded)

    def _slice(self, block: ChangeBlock) -> tuple[list[sql.Composable], list[object]]:
        """The conditions that pick the slice's rows, and their parameters; `TRUE` for the one slice of a dataset not split."""
        partition = block.partition
        conditions: list[sql.Composable] = [sql.SQL("TRUE")]
        params: list[object] = []
        if partition.starts_at is not None:
            if self.time_column is None:
                raise Fail("the slice has a time range: name the table's time column with time_column=")
            conditions.append(sql.SQL("r.{0} >= %s AND r.{0} < %s").format(sql.Identifier(self.time_column)))
            params += [partition.starts_at, partition.ends_at]
        for name, value in slice_columns(partition).items():
            conditions.append(sql.SQL("r.{} IS NOT DISTINCT FROM %s").format(sql.Identifier(name)))
            params.append(value)
        return conditions, params

    def _before(self, writing: Writing, key: str) -> Row | None:
        """The row as it is, else as it was before the delivery's first block removed it from the slice."""
        return super()._before(writing, key) or change_table.removed_row(writing, key)


class Appender(TableWriter):
    """Adds a row for each record a delivery sends, never changing a row already there (the `append` operation).

    Its change's record is written first, and the row only when that record is new, so a block
    sent again appends nothing twice; a delete is skipped, writing nothing (already current).
    """

    write_mode: WriteMode | None = "append"
    repeat_safe: RepeatSafe | None = "same_transaction"
    deletes: Deletes = "skip"  # the class's, so the catalog lists it too
    # Not read: a key may have many rows and nothing says which is the newest, so a change is
    # compared with the last value sent, which is the last row this route added.
    current = Destination.current

    def __init__(self, name: str, *, table: str, key: str) -> None:
        super().__init__(name, table=table, key=key, deletes="skip")

    def _change(self, writing: Writing, change: Change) -> Outcome:
        """Appends the change's row, unless an earlier attempt of the block did; skips a delete."""
        if change.op == "delete":
            return self._delete(writing, change)
        recorded = Recorded(change.idem_key, self.table, {self.key: self._key_of(change)}, "appended")
        if not change_table.record(writing, recorded):
            return Outcome("already_current")
        record = cast(Record, change.record)
        statement = sql.SQL("{} RETURNING to_jsonb(r)").format(_insert(self.table, record))
        added = writing.connection.execute(statement, [written(value) for value in record.values()]).fetchone()
        change_table.set_after(writing, change.idem_key, cast(Row, cast(tuple[object], added)[0]))
        return Outcome("applied")
