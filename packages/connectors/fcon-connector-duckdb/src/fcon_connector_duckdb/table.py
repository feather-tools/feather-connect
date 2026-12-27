"""A table a route writes: its columns, and a block's changes as rows DuckDB can join to it (design decisions 1 and 2).

`table_of` reads the table's columns and their types. `prepared` gives each change its key as the
table spells it, and finds the values that don't fit their column's type, in one query, so those
rows are refused before anything is written. `Rows` is a set of changes as a subquery: each
column's values one list parameter, cast to the column's type. Called by the writers
(`fcon_connector_duckdb.writing`) on their connection; never connects itself.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import cast

from fcon_connector_duckdb.connecting import Connection
from fcon_connector_duckdb.statements import Sql, filled, listed, quoted, table_name, trusted
from fcon_connector_duckdb.values import fitting, text_of
from fcon_sdk.changes import Change, Fail
from fcon_sdk.core.exact_json import exact_json

_COLUMNS = (
    "SELECT column_name, data_type FROM information_schema.columns WHERE table_catalog = current_database()"
    " AND table_schema = coalesce(?, current_schema()) AND table_name = ? AND is_generated = 'NEVER'"
    " ORDER BY ordinal_position"
)


@dataclass(frozen=True)
class Table:
    """A table as a route writes it: its name, its key column, and its columns' types by name, generated ones left out."""

    name: str
    key: str
    types: Mapping[str, Sql]

    @property
    def sql(self) -> Sql:
        """The table's name, quoted."""
        return table_name(self.name)

    @property
    def key_type(self) -> Sql:
        """The key column's type."""
        return self.types[self.key]

    def image(self, columns: Sequence[str]) -> Sql:
        """A row `t` of the table as a map from column to text: its parameter is the columns' names, `columns`."""
        texts = listed(filled("CAST(t.{column} AS VARCHAR)", column=quoted(name)) for name in columns)
        return filled("map(CAST(? AS VARCHAR[]), [{texts}])", texts=texts)


def table_of(connection: Connection, name: str, key: str, needed: Iterable[str] = ()) -> Table:
    """The table and its columns. Raises `Fail` when the database has no such table, or it lacks the key or a `needed` column."""
    schema, _, plain = name.rpartition(".")
    found = connection.execute(_COLUMNS, [schema or None, plain]).fetchall()
    if not found:
        raise Fail(f"there is no table {name} in the database")
    types = {cast(str, column): trusted(cast(str, spelled)) for column, spelled in found}
    if lacking := [column for column in dict.fromkeys((key, *needed)) if column not in types]:
        raise Fail(f"the table {name} has no column {', '.join(lacking)}")
    return Table(name, key, types)


@dataclass(frozen=True)
class Prepared:
    """A change ready to write: its number in the block, its row's key as text as the table spells it, its values by column."""

    number: int
    change: Change
    row_key: str
    values: Mapping[str, str | None]


def prepared(connection: Connection, table: Table, changes: Sequence[Change]) -> tuple[list[Prepared], dict[str, str]]:
    """The changes ready to write, in the block's order, and why each other one is refused, by `change_id`.

    A change is refused when its key or a value doesn't fit its column's type; the reason names the
    column and the type, never the value.
    """
    ready: list[Prepared] = []
    refused: dict[str, str] = {}
    numbered = [
        Prepared(number, change, key_text(table.key, change), _values_of(table, change))
        for number, change in enumerate(changes, start=1)
    ]
    for columns, group in _by_columns(numbered):
        rows = Rows.of(table, columns, group)
        for each, (row_key, *fits) in zip(group, rows.read(connection), strict=True):
            unfit = None if row_key is not None else table.key
            unfit = unfit or next((name for name, fit in zip(columns, fits, strict=True) if not fit), None)
            if unfit is not None:
                refused[each.change.change_id] = (
                    f"{unfit}: the value doesn't fit the column's type {table.types[unfit]}"
                )
            else:
                ready.append(Prepared(each.number, each.change, cast(str, row_key), each.values))
    return sorted(ready, key=lambda each: each.number), refused


def key_text(key: str, change: Change) -> str:
    """The change's row key as text: the record's key column `key`, else the key the hub gave it."""
    value = (change.record or {}).get(key)
    return change.key if value is None else cast(str, text_of(value))


def _values_of(table: Table, change: Change) -> dict[str, str | None]:
    """The record's values as text by column, the key's always among them; none for a delete.

    Raises `Fail` when the table lacks a column for a field.
    """
    if change.record is None:
        return {}
    if lacking := [name for name in change.record if name not in table.types]:
        raise Fail(f"the table {table.name} has no column {', '.join(lacking)}")
    values = {name: _text_for(value, table.types[name]) for name, value in change.record.items()}
    return values | {table.key: key_text(table.key, change)}


def _text_for(value: object, column_type: str) -> str | None:
    """A record's value as text for its column: for a JSON column, the value as JSON, so a text stays a JSON string."""
    if column_type == "JSON" and value is not None:
        return exact_json(value)
    return text_of(value)


def _by_columns(changes: Sequence[Prepared]) -> Iterator[tuple[tuple[str, ...], list[Prepared]]]:
    """The changes grouped by the columns they write, since one statement writes one set of columns; a delete writes none."""

    def columns(each: Prepared) -> tuple[str, ...]:
        return tuple(sorted(each.values))

    for written, group in groupby(sorted(changes, key=columns), key=columns):
        yield written, list(group)


def waves(changes: Sequence[Prepared]) -> Iterator[list[Prepared]]:
    """The changes in runs, in order, a key at most once in each: two changes of one key can't go in one statement."""
    wave: dict[str, Prepared] = {}
    for each in changes:
        if each.row_key in wave:
            yield list(wave.values())
            wave = {}
        wave[each.row_key] = each
    if wave:
        yield list(wave.values())


@dataclass(frozen=True)
class Rows:
    """Changes as a subquery with a row each: `number`, `change_ref`, `row_key` of the key's type, then a value `v<n>` per column.

    `sql` names no value; `params` are its lists, one per column of the subquery.
    """

    columns: tuple[str, ...]
    sql: Sql
    checked: Sql  # the same rows as `prepared` reads them: the key as the table spells it, and whether each value fits
    params: list[object]

    @classmethod
    def of(cls, table: Table, columns: Sequence[str], changes: Sequence[Prepared]) -> Rows:
        """The rows of changes that all write `columns`."""
        numbers = range(len(columns))
        given = listed(filled("unnest(CAST(? AS VARCHAR[])) AS g{n}", n=trusted(str(n))) for n in numbers)
        inner = filled(
            "SELECT unnest(CAST(? AS INTEGER[])) AS number, unnest(CAST(? AS VARCHAR[])) AS change_ref,"
            " unnest(CAST(? AS VARCHAR[])) AS row_key{given}",
            given=_after(given),
        )
        cast_values = listed(
            filled("CAST(g{n} AS {type}) AS v{n}", n=trusted(str(n)), type=table.types[name])
            for n, name in enumerate(columns)
        )
        fits = listed(
            filled(
                "g{n} IS NULL OR {value} IS NOT NULL", n=trusted(str(n)), value=fitting(Sql(f"g{n}"), table.types[name])
            )
            for n, name in enumerate(columns)
        )
        sql = filled(
            "SELECT number, change_ref, CAST(row_key AS {key_type}) AS row_key{values} FROM ({inner})",
            key_type=table.key_type,
            values=_after(cast_values),
            inner=inner,
        )
        checked = filled(
            "SELECT CAST({row_key} AS VARCHAR){fits} FROM ({inner}) ORDER BY number",
            row_key=fitting(Sql("row_key"), table.key_type),
            fits=_after(fits),
            inner=inner,
        )
        params: list[object] = [[each.number for each in changes], [each.change.idem_key for each in changes]]
        params.append([each.row_key for each in changes])
        params += [[each.values[name] for each in changes] for name in columns]
        return cls(tuple(columns), sql, checked, params)

    def read(self, connection: Connection) -> list[tuple[object, ...]]:
        """Each change's key as the table spells it, None when it doesn't fit, and whether each value fits, in the changes' order."""
        return connection.execute(self.checked, self.params).fetchall()


def rows_by_columns(table: Table, changes: Sequence[Prepared]) -> Iterator[tuple[Rows, list[Prepared]]]:
    """The changes as `Rows`, one per set of columns they write, each beside its own changes."""
    for columns, group in _by_columns(changes):
        yield Rows.of(table, columns, group), group


def _after(pieces: Sql) -> Sql:
    """The pieces as the rest of a list, a comma first; nothing when there are none."""
    return filled(", {pieces}", pieces=pieces) if pieces else pieces
