"""When a record changed, where a read by change got to, and the mark of a deleted record (design decisions 4 and 7).

`ChangedSince` names the parameter the API is asked by and the record's field that says when it
changed, a time or a day in ISO 8601. A read's position is `{"at": <time>, "of": <what was
read>}`: the hub takes the dataset's look-back off `at` before the next read. It is never later
than the read's start, since a record already passed may change before the read ends, and a
position of another path or parameters asks for everything, since what those left out was never
read. `Marked` tells a record the API keeps and says is deleted. Pure rules.
"""

from dataclasses import KW_ONLY, dataclass
from datetime import UTC, date, datetime

from fcon_connector_http.answers import MISSING, value_at
from fcon_sdk.changes import Fail, Record
from fcon_sdk.values import Position

type Moment = datetime | date  # a day where the API gives only days


@dataclass(frozen=True)
class ChangedSince:
    """The API gives only what changed since the time in the parameter `param`; a record's `field` says when it changed."""

    param: str
    _: KW_ONLY
    field: str

    def moment_of(self, record: Record) -> Moment | None:
        """When the record changed, a time without an offset taken as UTC; None when it doesn't say.

        Raises `Fail` naming the field, never its value, for one that is no time.
        """
        given = value_at(record, self.field)
        if given is MISSING or given in (None, ""):
            return None
        try:
            return _moment(given)
        except TypeError, ValueError, OverflowError:
            raise Fail(
                f"a record's \"{self.field}\" is not a time in ISO 8601, so its changes can't be asked for"
            ) from None

    def is_said_by(self, record: Record) -> bool:
        """Whether the record has the field at all, even empty."""
        return value_at(record, self.field) is not MISSING


def _moment(given: object) -> Moment:
    """The time or day a text spells; raises `TypeError` or `ValueError` for anything else."""
    if not isinstance(given, str):
        raise TypeError("not a text")
    try:
        return date.fromisoformat(given)
    except ValueError:
        moment = datetime.fromisoformat(given)
        return (moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)).astimezone(UTC)


def is_older(moment: Moment | None, than: Moment | None) -> bool:
    """Whether both are known and the first is earlier; a day compares with a time by its day."""
    if moment is None or than is None:
        return False
    if isinstance(moment, datetime) and isinstance(than, datetime):
        return moment < than
    return _day(moment) < _day(than)


def _day(moment: Moment) -> date:
    """The day of a time, or the day itself."""
    return moment.date() if isinstance(moment, datetime) else moment


def position_at(latest: Moment, began: datetime, of: str) -> Position:
    """The position after a read of `of` that `began` then and saw changes up to `latest`."""
    start = began if isinstance(latest, datetime) else began.date()
    return {"at": (start if is_older(start, latest) else latest).isoformat(), "of": of}


def asked_since(position: Position, of: str) -> Moment | None:
    """The time a read of `of` from `position` asks for changes since; None to ask for everything."""
    if not isinstance(position, dict) or position.get("of") != of:
        return None
    return _moment(position["at"])


def spelled(moment: Moment) -> str:
    """A time as the API is asked by it, in UTC: `2026-12-26T09:50:00Z`; a day as it is."""
    return moment.isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Marked:
    """The mark of a deleted record: its `field` holds `value`."""

    field: str
    value: object

    def is_on(self, record: Record) -> bool:
        """Whether the record has the mark; true and false are never the numbers 1 and 0, as they are in Python."""
        found = value_at(record, self.field)
        return found == self.value and isinstance(found, bool) is isinstance(self.value, bool)
