"""OData V2 values as the connector reads them from SAP and writes them into a query (design decisions 2, 3 and 6).

SAP writes a date (`Edm.DateTime`) as `/Date(<ms>)/`, midnight UTC, and a change time
(`Edm.DateTimeOffset`) as `/Date(<ms>+0000)/`, milliseconds since 1970 in UTC whatever the
offset after them says; a decimal as its text. `day_of`, `time_of` and `decimal_of` read them,
and raise `Fail` naming the field, never its value, for one that is not. `literal` and
`time_literal` write a value into a `$filter` or a key: a quote in a text doubled, a time in
UTC to the millisecond. Pure rules: they never call SAP.
"""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from fcon_sdk.changes import Fail

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ODATA_TIME = re.compile(r"/Date\((-?\d{1,15})(?:[+-]\d{4})?\)/")


def _moment(value: object) -> datetime | None:
    """The moment an OData `/Date(...)/` value names, in UTC; None for a value that is not one."""
    found = _ODATA_TIME.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        return None
    try:
        return EPOCH + timedelta(milliseconds=int(found.group(1)))
    except OverflowError:
        return None


def day_of(value: object, field: str) -> date:
    """The day an OData date names; raises `Fail` naming `field` for a value that is not one."""
    moment = _moment(value)
    if moment is None:
        raise Fail(f"SAP gave a {field} that is not an OData date")
    return moment.date()


def time_of(value: object, field: str) -> datetime:
    """The moment an OData change time names, an aware time in UTC; raises `Fail` naming `field` for one that is not."""
    moment = _moment(value)
    if moment is None:
        raise Fail(f"SAP gave a {field} that is not an OData time")
    return moment


def time_or_none(value: object, field: str) -> datetime | None:
    """The moment an OData change time names, or None when SAP gave none (null); raises `Fail` as `time_of` does."""
    return None if value is None else time_of(value, field)


def decimal_of(value: object, field: str) -> Decimal:
    """The decimal SAP's text spells; raises `Fail` naming `field` for a value that is not a finite decimal."""
    try:
        number = Decimal(value) if isinstance(value, str) else None
    except InvalidOperation:
        number = None
    if number is None or not number.is_finite():
        raise Fail(f"SAP gave a {field} that is not a decimal")
    return number


def literal(text: str) -> str:
    """A text as an OData literal: quoted, a quote in it doubled (`'O''Brien'`)."""
    return "'" + text.replace("'", "''") + "'"


def time_literal(moment: datetime) -> str:
    """A time as an OData `datetimeoffset` literal, in UTC to the millisecond: `datetimeoffset'2026-12-20T08:50:00.000Z'`."""
    spelled = moment.astimezone(UTC).isoformat(timespec="milliseconds").removesuffix("+00:00")
    return f"datetimeoffset'{spelled}Z'"
