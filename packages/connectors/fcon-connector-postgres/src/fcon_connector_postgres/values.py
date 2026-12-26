"""Values as the Postgres connector reads them, and a read's position as JSON (connector-postgres, design 5).

`kept` gives a value read from Postgres as Feather Connect keeps it: text, numbers, `Decimal`,
booleans, dates, times with a date, JSON objects and lists pass as they are; anything else (a
UUID, an interval, bytes) as its text. A cursor read's position is its last cursor value as JSON
(`position_of`), a time as ISO 8601 text, read back with the look-back taken off (`resumed_at`):
a look-back needs a position that is a date or time.
Pure rules: the reading module calls them; they never connect.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import cast

from psycopg.types.json import Jsonb

from fcon_sdk.changes import Fail
from fcon_sdk.values import Position

NOT_A_TIME = "the look-back (overlap=) needs a cursor column of dates or times: the read's position is not one"

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")  # a position of a column of dates
_KEPT = (str, int, float, Decimal, bool, date, dict, type(None))  # a datetime is a date too


def kept(value: object) -> object:
    """A value read from Postgres as Feather Connect keeps it; one of another type as its text."""
    if isinstance(value, list):
        return [kept(each) for each in cast(list[object], value)]
    if isinstance(value, _KEPT):
        return cast(object, value)  # a JSON object's items are JSON already
    if isinstance(value, bytes):
        return "\\x" + value.hex()  # as Postgres spells a bytea
    return str(value)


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


def written(value: object) -> object:
    """A record's value as a parameter of a write: a JSON object or list as JSON, any other as it is."""
    if isinstance(value, dict | list):
        return Jsonb(value)
    return value
