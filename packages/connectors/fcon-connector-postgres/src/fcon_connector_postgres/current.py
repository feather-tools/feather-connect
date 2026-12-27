"""The rows there are now for some keys, for the approval gate and for a fetch (approval-gate, decision 6; urgent-work-first, 3).

`rows_by_key` reads them in one query, taking no lock a writer waits for; the values are the
columns' own, never the row as JSON: a `numeric` is an exact decimal and a date a date, as a route
sends them, so the two compare. A source's `fetch` (`fcon_connector_postgres.reading`) calls it on
its read-only connection. The writers' `current` (`fcon_connector_postgres.writing`) call `rows_now`
on theirs, whose transaction Postgres itself then keeps read-only. Never connects itself.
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
from fcon_sdk.changes import Fail

# The key column's type by its name, for a cast that never cuts a key short: without a length, and
# with -1 for "none given", or `char` would be named as `character`, which a cast reads as one letter;
# and whether its text is its value: an enum, or a type (or a domain over one) of those given.
_KEY_TYPE = """
    SELECT format_type(t.oid, -1), t.typtype = 'e' OR format_type(coalesce(nullif(t.typbasetype, 0), t.oid), -1) = ANY(%s)
    FROM pg_type AS t WHERE t.oid = pg_typeof((SELECT r.{key} FROM {rows} AS r LIMIT 0))
"""
# The keys are cast, not the column, so the key's index is used.
_ROWS = "SELECT asked.key, r.* FROM unnest(%s::text[]) AS asked (key) JOIN {rows} AS r ON r.{key} = asked.key::{type}"
_HELD = "SELECT %s::text::{type}"
# The key types whose text, as a record's key spells it, casts back to the same value: a fetched key of
# one that won't cast, or finds no row, is not there. Any other type's key may be spelled otherwise (a
# `jsonb` "1001" as 1001, which casts back to a number; an array as [1, 2]), so a fetch never looks it up.
_TEXT_IS_VALUE = frozenset({
    "smallint", "integer", "bigint", "numeric", "real", "double precision", "boolean", "uuid", "text",
    "character varying", "bpchar", "citext", "date", "time without time zone",
    "timestamp without time zone", "timestamp with time zone",
})  # fmt: skip

type KeyedRow = tuple[
    str, dict[str, object]
]  # a row, its values as Feather Connect keeps them, after the key asked for


def rows_now(connection: Connection, table: str, key: str, keys: Sequence[str]) -> dict[str, Mapping[str, object]]:
    """The table's row of each key there is one for, by the key as it was asked, its values as Feather Connect keeps them.

    A key its column can't hold, such as a text for a column of numbers, has no row. Makes the
    connection's transaction read-only.
    """
    connection.execute("SET TRANSACTION READ ONLY")
    for name, loader in (("date", _Date), ("timestamp", _Timestamp), ("timestamptz", _Timestamptz)):
        connection.adapters.register_loader(name, loader)
    return dict(rows_by_key(connection, identifier(table), key, list(dict.fromkeys(keys))))


def rows_by_key(
    connection: Connection, rows: sql.Composable, key: str, keys: Sequence[str], *, fetching: bool = False
) -> list[KeyedRow]:
    """Every row of `rows` (a table, or a query as a subquery) whose `key` column is one of `keys`, each after the key asked for.

    A key its column can't hold has no row. When `fetching`, where a key with no row is a delete, a
    key column whose text is not its value (not an enum, nor of `_TEXT_IS_VALUE`) raises `Fail`
    before anything is looked up. Any other error is raised, a value refused by the query's own code
    included, so a caller never takes an error for "not there".
    """
    names = {"rows": rows, "key": sql.Identifier(key)}
    # Given parameters, a `%%` in a query is read as `%`, here as in the statement below.
    asked = connection.execute(sql.SQL(_KEY_TYPE).format(**names), (list(_TEXT_IS_VALUE),))
    found = cast(tuple[str, bool], asked.fetchone())
    key_type = sql.SQL(cast(LiteralString, found[0]))  # Postgres's own spelling of a type, quoted where it needs to be
    statement = sql.SQL(_ROWS).format(**names, type=key_type)
    if fetching and not found[1]:
        raise Fail(
            f"a key of type {found[0]} can't be looked up by the text a record's key is kept as: "
            "key the stream by a column of numbers, text, a uuid, a date, a time or an enum"
        )
    return _rows(connection, statement, sql.SQL(_HELD).format(type=key_type), list(keys))


def _rows(connection: Connection, statement: sql.Composed, held: sql.Composed, keys: list[str]) -> list[KeyedRow]:
    """The rows `statement` finds for the keys; one key its column can't hold refuses them all, so each half is then asked alone."""
    try:
        with connection.transaction():
            cursor = connection.execute(statement, (keys,))
    except psycopg.DataError:
        if len(keys) == 1:
            if _can_hold(connection, held, keys[0]):  # the key is fine: the rows' own code refused a value
                raise
            return []
        half = len(keys) // 2
        return _rows(connection, statement, held, keys[:half]) + _rows(connection, statement, held, keys[half:])
    names = [column.name for column in cursor.description or ()][1:]
    return [
        (cast(str, asked), {name: kept(value) for name, value in zip(names, values, strict=True)})
        for asked, *values in cursor.fetchall()
    ]


def _can_hold(connection: Connection, held: sql.Composed, key: str) -> bool:
    """Whether the key column's type takes `key`, as `held` casts it."""
    try:
        with connection.transaction():
            connection.execute(held, (key,))
    except psycopg.DataError:
        return False
    return True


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
