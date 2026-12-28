"""What a connector to a database of tables shares with the next one (connector-duckdb, design decision 7; R13.16).

A connector package never depends on another, so what the Postgres and DuckDB connectors both need
word for word is here: a general table part's key and change from the options a flow gives it
(`read_general`, `write_general`), how a value read from a column is kept (`kept`), a cursor
read's position as JSON and where the next read starts (`position_of`, `resumed_at`), which of a
slice's values name a column (`slice_columns`), and how long the record of changes is kept and how
a slice's removed row is named in it (`KEPT_FOR`, `removed_ref`; ADR 0042). Pure rules: no SQL, no
driver, never connects.
"""

import re
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import cast

from fcon_sdk.change_detection import Cursor, Full
from fcon_sdk.changes import ChangeBlock, Fail
from fcon_sdk.core.keys import block_key
from fcon_sdk.kit.parts import General
from fcon_sdk.values import JsonValue, Partition, Position

READ_OPTIONS = ("key", "cursor", "overlap", "delete_cap", "block_size")  # what a flow may set on a stream of rows
WRITE_NEEDS = ("table", "key")  # what an operation on a table can't do without
WRITE_OPTIONS = (*WRITE_NEEDS, "deletes", "soft_column")  # what a flow may set on one that writes by key
DELETE_CAP = 0.2  # the share of a dataset a full read may delete, unless the flow says
BLOCK_SIZE = 500  # rows a read gives per block, unless the flow says (connector-postgres, design decision 5)
KEPT_FOR = timedelta(days=30)  # how long a delivery can be reversed (ADR 0042)
# The slice values a time field gives its slice (`ByDay`, `ByMonth`): matched by the slice's time range, not by a column.
TIME_SLICE_VALUES = frozenset({"day", "month"})
NOT_A_TIME = "the look-back (overlap=) needs a cursor column of dates or times: the read's position is not one"

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")  # a position of a column of dates
_KEPT = (str, int, float, Decimal, bool, date, type(None))  # a datetime is a date too


def read_general(options: Mapping[str, object]) -> General:
    """A stream's key and how change is found, from the flow's options: by its cursor column, else full reads."""
    cursor = cast(str | None, options.get("cursor"))
    if cursor is None:
        return General(str(options["key"]), Full(cast(float, options.get("delete_cap", DELETE_CAP))))
    return General(str(options["key"]), Cursor(cursor, cast(timedelta | None, options.get("overlap"))))


def write_general(options: Mapping[str, object]) -> General:
    """An operation's key, from the flow's options."""
    return General(str(options["key"]))


def kept(value: object, spelled: Callable[[object], str]) -> object:
    """A value read from a column as Feather Connect keeps it; one of another type as `spelled` writes it.

    Text, numbers, `Decimal`, booleans, dates and times with a date pass as they are, and so do
    the values inside a list or an object, one by one.
    """
    if isinstance(value, _KEPT):
        return cast(object, value)
    if isinstance(value, list):
        return [kept(each, spelled) for each in cast(list[object], value)]
    if isinstance(value, dict):
        items = cast(dict[object, object], value).items()
        return {str(name): kept(each, spelled) for name, each in items}
    return spelled(value)


def position_of(value: object) -> Position:
    """A cursor value as a JSON position: a date or time as ISO 8601 text, a whole number or text as it is, else its text."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int | str):
        return value
    return str(value)


def resumed_at(position: Position, overlap: timedelta | None) -> object:
    """Where a cursor read starts: the position, less the look-back when the position is a time.

    From a day alone it starts at the whole day the look-back reaches, so that day's rows are read too.
    Raises `Fail` for a look-back from a text position that is not a date or time.
    """
    if not overlap or not isinstance(position, str):
        return position
    try:
        resumed = datetime.fromisoformat(position) - overlap
    except ValueError:
        raise Fail(NOT_A_TIME) from None
    return resumed.date() if _DAY.fullmatch(position) else resumed


def slice_columns(partition: Partition) -> dict[str, JsonValue]:
    """The slice's values that name a column of the table: for a slice with a time range, all but its day and month."""
    if partition.starts_at is None:
        return dict(partition.values)
    return {name: value for name, value in partition.values.items() if name not in TIME_SLICE_VALUES}


def removed_ref(block: ChangeBlock, row_key: str) -> str:
    """How the record of changes names a row the delivery's first block removed from its slice."""
    return f"{block_key(block.delivery_id, 0)}:removed:{row_key}"
