"""The rows a table has now for a block's keys, read for the approval gate (approval-gate, decision 6).

`rows_now` reads them in one query, in a transaction Postgres itself keeps read-only, and takes no
lock a writer waits for. The values are the columns' own, never the row as JSON: a `numeric` is an
exact decimal and a date a date, as a route sends them, so the two compare. Called by the writers'
`current` (`fcon_connector_postgres.writing`) on their connection; never connects itself.
"""

from collections.abc import Mapping, Sequence
from typing import ClassVar, LiteralString, cast

import psycopg
from psycopg import sql
from psycopg.abc import AdaptContext, Buffer
from psycopg.adapt import Loader
from psycopg.types.datetime import DateLoader, TimestampLoader, TimestamptzLoader

from fcon_connector_postgres.connecting import Connection, identifier
from fcon_connector_postgres.values import kept

# The key column's type by its name, for a cast that never cuts a key short: without a length, and
# with -1 for "none given", or `char` would be named as `character`, which a cast reads as one letter.
_KEY_TYPE = "SELECT format_type(pg_typeof((SELECT r.{key} FROM {table} AS r LIMIT 0))::oid, -1)"
# The keys are cast, not the column, so the key's index is used.
_ROWS = "SELECT asked.key, r.* FROM unnest(%s::text[]) AS asked (key) JOIN {table} AS r ON r.{key} = asked.key::{type}"


def rows_now(connection: Connection, table: str, key: str, keys: Sequence[str]) -> dict[str, Mapping[str, object]]:
    """The table's row of each key there is one for, by the key as it was asked, its values as Feather Connect keeps them.

    A key its column can't hold, such as a text for a column of numbers, has no row. Makes the
    connection's transaction read-only.
    """
    connection.execute("SET TRANSACTION READ ONLY")
    for name, loader in (("date", _Date), ("timestamp", _Timestamp), ("timestamptz", _Timestamptz)):
        connection.adapters.register_loader(name, loader)
    names = {"table": identifier(table), "key": sql.Identifier(key)}
    found = cast(tuple[str], connection.execute(sql.SQL(_KEY_TYPE).format(**names)).fetchone())
    key_type = sql.SQL(cast(LiteralString, found[0]))  # Postgres's own spelling of a type, quoted where it needs to be
    return _rows(connection, sql.SQL(_ROWS).format(**names, type=key_type), list(dict.fromkeys(keys)))


def _rows(connection: Connection, statement: sql.Composed, keys: list[str]) -> dict[str, Mapping[str, object]]:
    """The rows `statement` finds for the keys; one key its column can't hold refuses them all, so each half is then asked alone."""
    try:
        with connection.transaction():
            cursor = connection.execute(statement, (keys,))
    except psycopg.DataError:
        if len(keys) == 1:
            return {}
        half = len(keys) // 2
        return _rows(connection, statement, keys[:half]) | _rows(connection, statement, keys[half:])
    names = [column.name for column in cursor.description or ()][1:]
    return {
        cast(str, asked): {name: kept(value) for name, value in zip(names, values, strict=True)}
        for asked, *values in cursor.fetchall()
    }


class _SpelledOut(Loader):
    """Reads a date or time as its own type (`typed`) does, or as Postgres spells it when Python can't hold it, such as `infinity`.

    Else one such value, even in a column the route never sends, would fail the whole read.
    """

    typed: ClassVar[type[Loader]]

    def __init__(self, oid: int, context: AdaptContext | None = None) -> None:
        super().__init__(oid, context)
        self._typed = self.typed(oid, context)

    def load(self, data: Buffer) -> object:
        """The value, or its text."""
        try:
            return self._typed.load(data)
        except psycopg.DataError:
            return bytes(data).decode()


class _Date(_SpelledOut):
    """A `date`, or its text."""

    typed = DateLoader


class _Timestamp(_SpelledOut):
    """A `timestamp`, or its text."""

    typed = TimestampLoader


class _Timestamptz(_SpelledOut):
    """A `timestamptz`, or its text."""

    typed = TimestamptzLoader
