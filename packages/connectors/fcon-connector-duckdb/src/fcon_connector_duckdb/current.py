"""The rows there are now for some keys, for a fetch and for the approval gate (approval-gate, decision 6; urgent-work-first, 3).

A record's key is text; the key column has a type of its own. Each key is cast to that type, so a
key it can't hold has no row, and the rows come in one query. A source's `fetch`
(`fcon_connector_duckdb.reading`) and the writers' `current` (`fcon_connector_duckdb.writing`) call
`rows_by_key` on their connection. Never connects itself.
"""

from collections.abc import Sequence
from typing import cast

from fcon_connector_duckdb.connecting import Connection
from fcon_connector_duckdb.statements import Sql, filled, quoted, trusted
from fcon_connector_duckdb.values import fitting, kept
from fcon_sdk.changes import Fail

# The key types whose text, as a record's key spells it, casts back to the same value, by the word they
# start with; TIMESTAMP_NS and the like, whose text loses digits, do not. A fetched key of one of
# these that finds no row is not there; any other type's key may be spelled otherwise, so a fetch
# never looks it up.
TEXT_IS_VALUE = frozenset({
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT",
    "UHUGEINT", "DECIMAL", "FLOAT", "DOUBLE", "BOOLEAN", "UUID", "VARCHAR", "DATE", "TIME", "TIMESTAMP", "ENUM",
})  # fmt: skip

type KeyedRow = tuple[str, dict[str, object]]  # a row, as Feather Connect keeps it, after the key asked for


def columns_of(connection: Connection, rows: Sql) -> dict[str, str]:
    """The columns of a table, or of a query as a subquery, and their types, by name."""
    described = connection.execute(filled("SELECT * FROM {rows} AS r LIMIT 0", rows=rows)).description or []
    return {name: str(column_type) for name, column_type, *_ in described}


def rows_by_key(
    connection: Connection, rows: Sql, key: str, keys: Sequence[str], *, fetching: bool = False
) -> list[KeyedRow]:
    """Every row of `rows` whose `key` column is one of `keys`, each after the key asked for; a key it can't hold has none.

    When `fetching`, where a key with no row is a delete, a key column whose text is not its value
    raises `Fail` before anything is looked up.
    """
    types = columns_of(connection, rows)
    if key not in types:
        raise Fail(f"there is no column {key} to find a record by")
    key_type = types[key]
    if fetching and not is_text_its_value(key_type):
        raise Fail(
            f"a key of type {key_type} can't be looked up by the text a record's key is kept as: "
            "key the stream by a column of numbers, text, a uuid, a date, a time or an enum"
        )
    statement = filled(
        "SELECT asked.key, r.* FROM (SELECT unnest(CAST(? AS VARCHAR[])) AS key) AS asked"
        " JOIN {rows} AS r ON r.{column} = {asked}",
        rows=rows,
        column=quoted(key),
        asked=fitting(Sql("asked.key"), trusted(key_type)),
    )
    found = connection.execute(statement, [list(keys)]).fetchall()
    return [(cast(str, asked), row_of(types, values)) for asked, *values in found]


def row_of(types: dict[str, str], values: Sequence[object]) -> dict[str, object]:
    """A row's values by column, each as Feather Connect keeps it."""
    return {name: kept(value, types[name]) for name, value in zip(types, values, strict=True)}


def is_text_its_value(column_type: str) -> bool:
    """Whether a value of the type, written as text, casts back to the same value: not for a list, whatever it holds."""
    word = column_type.split("(", 1)[0].split(" ", 1)[0]
    return word in TEXT_IS_VALUE and not column_type.endswith("]")
