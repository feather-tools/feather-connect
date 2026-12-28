"""Values as the DuckDB connector writes and reads them (connector-duckdb, design decision 1 and 6).

A record's value is handed to DuckDB as text (`text_of`) and cast by DuckDB to its column's type, so a
decimal keeps its digits and one rule covers every type. `kept` gives a value read as Feather
Connect keeps it (`fcon_sdk.kit.tables.kept`), a JSON column's text as the JSON it holds; one of
another type (a UUID, an interval, bytes) as DuckDB spells it. Pure rules: never connects.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

from fcon_connector_duckdb.statements import Sql, filled
from fcon_sdk.core.exact_json import exact_json, read_exact_json
from fcon_sdk.kit import tables


def text_of(value: object) -> str | None:
    """A value as text DuckDB casts to any type that can hold it; None stays None.

    A time with an offset is given in UTC, one without is taken as UTC, as every session is; an
    object or list as JSON; a whole number Python spells with an exponent (`1e+16`) with all its digits.
    """
    match value:
        case None:
            return None
        case bool():
            return "true" if value else "false"
        case datetime() if value.tzinfo is not None:
            return value.astimezone(UTC).isoformat()
        case float() | Decimal() if "E" in (spelled := str(value)).upper() and "-" not in spelled[1:]:
            return str(int(value)) if value == int(value) else spelled
        case dict() | list():
            return exact_json(cast(object, value))
        case _:
            return str(value)


_WHOLE_NUMBERS = frozenset({
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
})  # fmt: skip


def fitting(text: Sql, column_type: Sql) -> Sql:
    """SQL for a text as a value of the column's type, NULL when it doesn't fit it.

    DuckDB rounds a text to a whole number (`1.4` to 1), which would make two keys one: a fraction doesn't fit.
    """
    cast_to = filled("TRY_CAST({text} AS {type})", text=text, type=column_type)
    if column_type not in _WHOLE_NUMBERS:
        return cast_to
    whole = "CASE WHEN regexp_full_match({text}, '\\s*[+-]?[0-9]+(\\.0*)?\\s*') THEN {cast} END"
    return filled(whole, text=text, cast=cast_to)


def kept(value: object, column_type: str) -> object:
    """A value read from a column of that type as Feather Connect keeps it."""
    if column_type == "JSON" and isinstance(value, str):
        return read_exact_json(value)
    return tables.kept(value, _spelled)


def _spelled(value: object) -> str:
    """The text of a value Feather Connect has no type for: bytes as DuckDB spells a blob, each in hexadecimal."""
    return "".join(f"\\x{byte:02X}" for byte in value) if isinstance(value, bytes) else str(value)
