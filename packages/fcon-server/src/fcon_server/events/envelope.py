"""Reading pushed events: the one shape both the receiver and `fcon data push` read (webhooks decision 5).

An event is a JSON object: `{"id": "evt-1", "record": {...}}` for a full event,
`{"id": "evt-2", "key": "1001"}` for a trigger event, with optional `sequence`, `time` (ISO 8601
with its offset), `source`, `type` and `deleted`. `event_of` reads one; `events_in` reads a
request's body, one event object or a list of them. Numbers stay exact decimals, never floats
(owner, 18-Dec-2026). Nothing here touches the database: `store_events` checks the rest.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import cast

from fcon_sdk.core.exact_json import read_exact_json
from fcon_server.events.inbox import Event, EventRefusedError

type Line = dict[str, object]


class BodyNotJsonError(ValueError):
    """A body is not UTF-8 JSON holding an event object or a list."""


class NotAnEventError(Exception):
    """A JSON object is not an event: the message says what is wrong."""


def _text(name: str, value: object) -> str | None:
    """An optional text field's value; raises `NotAnEventError` when it is not a text."""
    if value is not None and not isinstance(value, str):
        raise NotAnEventError(f"{name} is a text")
    return value


def _whole_number(name: str, value: object) -> int | None:
    """An optional whole number field's value; raises `NotAnEventError` when it is not one."""
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise NotAnEventError(f"{name} is a whole number")
    return value


def _time(name: str, value: object) -> datetime | None:
    """An optional time field's value, ISO 8601 with its offset; raises `NotAnEventError` when it is not one."""
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(str(value)) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise NotAnEventError(f"{name} is a time with its offset")
    return moment


def _record(value: object) -> Mapping[str, object] | None:
    """A full event's record; raises `NotAnEventError` when it is not a JSON object."""
    if value is not None and not isinstance(value, dict):
        raise NotAnEventError("record is a JSON object")
    return cast(Mapping[str, object] | None, value)


def _key(value: object) -> str | None:
    """A trigger event's key as text; raises `NotAnEventError` when it is neither a text nor a whole number."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise NotAnEventError("key is a text or a whole number")
    return str(value)


def _deleted(value: object) -> bool:
    """Whether a full event says its record was deleted; raises `NotAnEventError` when it is not true or false."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise NotAnEventError("deleted is true or false")
    return value


_FIELDS = frozenset({"id", "record", "key", "sequence", "time", "source", "type", "deleted"})


def event_of(line: Line) -> Event:
    """The event one JSON object gives; raises `NotAnEventError`, saying what is wrong, when it is not one."""
    if unknown := sorted(set(line) - _FIELDS):
        raise NotAnEventError(f"{', '.join(unknown)} is not a field of an event")
    event_id = line.get("id")
    if not isinstance(event_id, str):
        raise NotAnEventError("an event needs its id, a text")
    return Event(
        event_id,
        record=_record(line.get("record")),
        key=_key(line.get("key")),
        sequence=_whole_number("sequence", line.get("sequence")),
        time=_time("time", line.get("time")),
        source=_text("source", line.get("source")),
        type=_text("type", line.get("type")),
        is_deleted=_deleted(line.get("deleted")),
    )


def events_in(body: bytes) -> list[Event]:
    """The events of a request's body: one event object, or a list of them, in order.

    Raises `BodyNotJsonError` when the body is not UTF-8 JSON holding an object or a list, and
    `EventRefusedError`, naming the event by its place from 1, for an item that is not an event.
    """
    try:
        found: object = read_exact_json(body.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError and json's JSONDecodeError are both ValueErrors
        raise BodyNotJsonError("the body is not JSON") from None
    if isinstance(found, dict):
        found = [cast(object, found)]
    if not isinstance(found, list):
        raise BodyNotJsonError("the body is neither an event object nor a list of them")
    events: list[Event] = []
    for number, item in enumerate(cast(list[object], found), start=1):
        try:
            if not isinstance(item, dict):
                raise NotAnEventError("an event is a JSON object")
            events.append(event_of(cast(Line, item)))
        except NotAnEventError as err:
            raise EventRefusedError(number, str(err)) from None
    return events
