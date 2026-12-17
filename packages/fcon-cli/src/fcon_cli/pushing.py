"""The `fcon data push <dataset> <file>` command (events-and-readiness, design decision 10).

A developer's stand-in for issue 58's receiver: it reads a JSON-lines file of events, one a line
(`{"id": "evt-1", "record": {...}}` for a full event, `{"id": "evt-2", "key": "1001"}` for a
trigger event, with optional `sequence`, `time`, `source`, `type` and `deleted`), and stores them
through `fcon_server.events.inbox.store_events` in one transaction, as `system:fcon-data` in the
request's tenant. It prints how many events were taken and how many were repeats; a worker and a
server do the rest. Every refusal is a problem through the error helper, naming the line.
"""

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TextIO, cast

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings
from fcon_sdk.core.exact_json import read_exact_json
from fcon_server.events.inbox import Event, EventRefusedError, NotPushedError, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.users.tenant import request_tenant

ACTOR = "system:fcon-data"

type Line = dict[str, object]


class NotAnEventError(Exception):
    """A line of the file is a JSON object but not an event: the message says what is wrong."""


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
    """The event one line of the file gives; raises `NotAnEventError`, saying what is wrong, when it is not one."""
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


def _line(path: Path, number: int, text: str) -> Line:
    """The JSON object on one line of the file; raises ProblemError naming the line when it is not one."""
    try:
        found: object = read_exact_json(text)  # numbers stay exact decimals, never floats (owner, 18-Dec-2026)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise ProblemError(problems.line_not_an_object(str(path), number))
    return cast(Line, found)


def read_events(path: Path) -> list[tuple[int, Event]]:
    """The file's events, each with its line number; blank lines are skipped.

    Raises ProblemError when the file cannot be read, or a line is not a JSON object or not an event.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise ProblemError(problems.file_unreadable(str(path), getattr(err, "strerror", None) or str(err))) from None
    events: list[tuple[int, Event]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            events.append((number, event_of(_line(path, number, line))))
        except NotAnEventError as err:
            raise ProblemError(problems.event_not_readable(str(path), number, str(err))) from None
    return events


def counts_line(taken: int, repeated: int) -> str:
    """What a push did, in one line: "2 events taken, 1 repeated (already taken)"."""
    events = "event" if taken == 1 else "events"
    return f"{taken} {events} taken, {repeated} repeated (already taken)"


def push(settings: DatabaseSettings, dataset_name: str, path: Path, out: TextIO) -> None:
    """Stores the file's events in the dataset's inbox in one transaction, and says on `out` how many were taken.

    Raises ProblemError for a file or line it cannot read, an event the inbox refuses (by its line,
    nothing stored), a dataset the catalog does not have, or one not fed by events.
    """
    numbered = read_events(path)
    store = open_store(settings)
    context = Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"cli-{new_id()}")
    with store.transaction(context) as tx:
        try:
            dataset = pushed_dataset(tx, dataset_name)
        except LookupError:
            raise ProblemError(problems.no_such_dataset(dataset_name)) from None
        except NotPushedError:
            raise ProblemError(problems.dataset_not_pushed(dataset_name)) from None
        try:
            counts = store_events(tx, dataset, [event for _, event in numbered])
        except EventRefusedError as err:
            line = numbered[err.number - 1][0]
            raise ProblemError(problems.event_not_readable(str(path), line, err.reason)) from None
    print(counts_line(counts.taken, counts.repeated), file=out)
