"""What an answer of the API holds: its JSON, a place in it, its records, whether it says there is more, its message.

`answer_in` reads an answer's JSON strictly, a number with a point as the decimal it spells.
`value_at` follows a dotted place, `holding` finds the objects a test picks wherever the answer
holds them, `says_more` tells an answer that itself names a next page. An answer is outside
input and may repeat what was sent: `api_message` gives the API's own message, cut, the only text
of an answer that reaches a reason. Pure rules: nothing here calls the API.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sized
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, cast

from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail, Record

LONGEST_MESSAGE = 300  # characters of the API's own message a reason holds
NO_CONTENT = 204  # the status of an answer that has no body
_DEEPEST = 4  # how many objects or lists deep `holding` looks
_MESSAGE_FIELDS = ("message", "detail", "title", "error_description", "error", "errors")
# The fields in which an answer commonly says there is another page, at its top or under one of _ABOUT_PAGES.
_MORE_FIELDS = ("next", "next_page", "nextPage", "next_url", "nextLink", "@odata.nextLink",
                "next_cursor", "nextCursor", "next_page_token", "nextPageToken", "has_more", "hasMore")  # fmt: skip
PARTIAL = 206  # a part of what was asked for: the rest is there
_RANGE = re.compile(r"\w+ (?P<first>\d+)-(?P<last>\d+)/(?P<total>\d+|\*)")  # Content-Range: "items 0-99/500"
_MORE_FLAGS = ("has_more", "hasMore")  # of `_MORE_FIELDS`, those that are true or false, not a cursor
_ABOUT_PAGES = ("links", "_links", "meta", "paging", "pagination")
_LINK = re.compile(r"<([^<>]*)>([^<]*)")  # each address a `Link` header gives, and what it says of it
# Each parameter of a link: its name, and its value, a quoted one taken whole, so the text of another, such as a
# title, is never read as one; spaces may be around "=" (RFC 8288).
_PARAMETER = re.compile(r';\s*([^\s;=]+)\s*(?:=\s*("(?:[^"\\]|\\.)*"|[^;,]*))?')


class _Missing:
    """The type of `MISSING`."""


MISSING = _Missing()
"""What `value_at` gives for a place the value does not have: a place that holds null gives None."""


@dataclass(frozen=True)
class Answer:
    """An answer of the API as a flow's own function is given it: its status, headers (names in lower case) and JSON.

    `records` are the records found in it, for a function that says how pages follow, and
    `redirected_to` the address that gave it, when a redirect made it another than the one called.
    """

    status: int
    headers: Mapping[str, str]
    body: Any = field(repr=False)  # Any: the API's own JSON, which the flow knows
    records: tuple[Record, ...] = field(default=(), repr=False)
    redirected_to: str | None = field(default=None, repr=False)


def _refused_constant(_: str) -> object:
    """Refuses `NaN` and `Infinity`, which JSON does not have."""
    raise ValueError("not JSON")


def _json(body: bytes) -> object:
    """The value JSON text spells, read strictly; raises `ValueError` for text that is not JSON, or nested too deep."""
    try:
        return cast(object, json.loads(body, parse_float=Decimal, parse_constant=_refused_constant))
    except RecursionError:
        raise ValueError("nested too deep") from None


def answer_in(answer: WebAnswer, path: str) -> Answer:
    """The answer with its JSON read, null for "no content"; raises `Fail` naming `path` for one that is not JSON."""
    try:
        body = None if answer.status == NO_CONTENT else _json(answer.body)
        return Answer(answer.status, answer.headers, body, redirected_to=answer.redirected_to)
    except ValueError:
        raise Fail(f"the answer of {path} is not JSON") from None


def is_json_or_empty(answer: WebAnswer) -> bool:
    """Whether the answer's body is JSON, or nothing: another, such as a page, is hardly the API's own."""
    if not answer.body.strip():
        return True
    try:
        _json(answer.body)
    except ValueError:
        return False
    return True


def text_of(value: object) -> str | None:
    """A key or an id as text, a number as it is written; None for null, a place that isn't there, or something else."""
    return (
        str(value) if isinstance(value, str | int | Decimal) and not isinstance(value, bool) and value != "" else None
    )


def key_in(record: Record, key: str) -> str | None:
    """The record's key as the hub keeps it, its text; None for a record without one."""
    value = record.get(key)
    return None if value is None else str(value)


def value_at(value: object, place: str) -> object:
    """The value at a dotted `place` ("data.orders"), a field named so whole first; `MISSING` when it has none."""
    if not isinstance(value, Mapping):
        return MISSING
    fields = cast(Mapping[str, object], value)
    name, _, inside = place.partition(".")
    if place in fields:
        return fields[place]
    return value_at(fields[name], inside) if inside and name in fields else MISSING


def holding(value: object, is_wanted: Callable[[Record], bool]) -> list[Record]:
    """The objects in `value` that are wanted, the outermost first; what is inside one of them is not looked at."""
    return list(_wanted(value, is_wanted, _DEEPEST))


def _wanted(value: object, is_wanted: Callable[[Record], bool], deeper: int) -> Iterator[Record]:
    """`holding`, looking at most `deeper` objects or lists further in."""
    if isinstance(value, dict) and is_wanted(cast(Record, value)):
        yield cast(Record, value)
    elif deeper and isinstance(value, dict | list):
        inside = cast(dict[str, object], value).values() if isinstance(value, dict) else cast(list[object], value)
        for each in inside:
            yield from _wanted(each, is_wanted, deeper - 1)


def next_link(headers: Mapping[str, str]) -> str | None:
    """The address the `Link` header names as the next page's (RFC 8288), or None."""
    for address, about in _LINK.findall(headers.get("link", "")):
        relations = [value for name, value in _PARAMETER.findall(about) if name.lower() == "rel"]
        if relations and "next" in relations[0].strip().strip('"').lower().split():
            return address
    return None


def says_more(answer: Answer) -> bool:
    """Whether the answer itself says there is another page: in its `Link` header, as a part (206), or in a field commonly used for it."""
    if next_link(answer.headers) is not None or _is_part(answer):
        return True
    about = [answer.body, *(value_at(answer.body, name) for name in _ABOUT_PAGES)]
    return any(_is_more(name, value_at(each, name)) for each in about for name in _MORE_FIELDS)


def _is_part(answer: Answer) -> bool:
    """Whether a 206 answer gives a part of the list that doesn't reach its end, as its `Content-Range` says, if it says."""
    if answer.status != PARTIAL:
        return False
    found = _RANGE.fullmatch(answer.headers.get("content-range", "").strip())
    return found is None or found["total"] == "*" or int(found["last"]) + 1 < int(found["total"])


def _is_more(name: str, value: object) -> bool:
    """Whether a field's value says there is another page: any but false, 0 or empty for "has more"; else a cursor or a link, 0 one too."""
    if name in _MORE_FLAGS:
        return value is not MISSING and bool(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, Mapping | list):  # a link given as an object, such as {"href": ...}
        return bool(cast(Sized, value))
    return isinstance(value, int | float | Decimal) or (isinstance(value, str) and value != "")


def api_message(answer: WebAnswer) -> str | None:
    """The API's own message in an answer, on one line and cut to `LONGEST_MESSAGE`; None when it gives none."""
    try:
        found = _message(_json(answer.body))
    except ValueError:
        return None
    said = " ".join((found or "").split())
    return (said if len(said) <= LONGEST_MESSAGE else said[:LONGEST_MESSAGE] + "...") or None


def _message(value: object) -> str | None:
    """The first text under a field an API commonly gives its message in; no other field's value is ever given."""
    if isinstance(value, list):
        return _text_or_message(cast(list[object], value)[0]) if value else None
    if not isinstance(value, Mapping):
        return None
    given = cast(Mapping[str, object], value)
    return next((found for name in _MESSAGE_FIELDS if (found := _text_or_message(given.get(name)))), None)


def _text_or_message(value: object) -> str | None:
    """The value when it is a text, else the message in it."""
    return value if isinstance(value, str) else _message(value)
