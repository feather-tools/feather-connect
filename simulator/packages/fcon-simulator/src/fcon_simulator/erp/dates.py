"""OData V2's dates and times, as ERP 1 writes them (design decision 2): milliseconds since 1970 in UTC.

A date (`Edm.DateTime`) is `/Date(<ms>)/` at midnight UTC; a time (`Edm.DateTimeOffset`)
`/Date(<ms>+0000)/`. odata.py writes an entity's with these, related.py its related records'.
Pure rules: they hold no state.
"""

from datetime import UTC, date, datetime, time, timedelta

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def milliseconds(moment: datetime) -> int:
    """Milliseconds since 1970 in UTC, as OData V2 writes a time."""
    return (moment - EPOCH) // timedelta(milliseconds=1)


def odata_date(day: str) -> str:
    """An ISO day ("2030-01-01") as an `Edm.DateTime`: `/Date(<ms>)/` at midnight UTC."""
    return f"/Date({milliseconds(datetime.combine(date.fromisoformat(day), time(), UTC))})/"


def odata_time(moment: datetime) -> str:
    """A time as an `Edm.DateTimeOffset`: `/Date(<ms>+0000)/`."""
    return f"/Date({milliseconds(moment)}+0000)/"
