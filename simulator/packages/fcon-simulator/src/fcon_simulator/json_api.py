"""The plain JSON API the light systems, ERP 1 and POS 1, both answer in (light-simulator, design decision 2).

Errors are `{"error": "<what is wrong>"}` with the usual status, the common failure scenarios'
answers too (`COMMON_ANSWERS`). A list is read a page at a time, changed since a time
(`list_query`, `page_of`), each record carrying when it last changed (`changed_records`), oldest
change first. Times are ISO 8601 in UTC. Internal to the simulator package: not in the kit's names.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi.responses import JSONResponse

from fcon_simulator.kit import Answer, Entry, Refusal, SystemState, parse_time

DEFAULT_PER_PAGE = 100  # records on a page when a program names no size
MAX_PER_PAGE = 200  # the largest page a program may ask for
MAX_PAGE_DIGITS = 9  # a page number or size longer than this is refused, never turned into a huge int
RETRY_AFTER_SECONDS = 60  # what a call limit tells the caller to wait, as the kit's common scenario does


class BadQuery(Refusal):
    """A query value a program sent that the system cannot use (400)."""

    status = 400


class NotSignedIn(Refusal):
    """A call made without a current access token (401)."""

    status = 401


def error_answer(refusal: Refusal) -> JSONResponse:
    """The answer to `refusal`: its status, and what is wrong as `{"error": ...}`."""
    return JSONResponse({"error": str(refusal)}, status_code=refusal.status)


def _error(status: int, message: str, headers: Mapping[str, str] | None = None) -> Answer:
    """A common scenario's answer in the light systems' error format."""
    return lambda: JSONResponse({"error": message}, status_code=status, headers=headers)


COMMON_ANSWERS: Mapping[str, Answer] = {
    "refused-call": _error(403, "The call was refused."),
    "failed-call": _error(500, "The system failed to answer the call."),
    "call-limit-reached": _error(
        429,
        f"Too many calls: try again in {RETRY_AFTER_SECONDS} seconds.",
        {"Retry-After": str(RETRY_AFTER_SECONDS)},
    ),
    "sign-in-expired": _error(401, "The sign-in has expired."),
    "sign-in-refused": _error(401, "The sign-in was refused."),
}


@dataclass(frozen=True)
class ListQuery:
    """What a program asks of a list: changed since when (None: everything), which page, how many to a page."""

    changed_since: datetime | None
    page: int
    per_page: int


def list_query(params: Mapping[str, str]) -> ListQuery:
    """The list query `params` give (`changed_since`, `page`, `per_page`), or BadQuery saying what is wrong."""
    since_text = params.get("changed_since")
    try:
        changed_since = None if since_text is None else parse_time(since_text)
    except Refusal as refusal:
        raise BadQuery(f"changed_since: {refusal}") from None
    page = _whole_number(params, "page", 1, None)
    per_page = _whole_number(params, "per_page", DEFAULT_PER_PAGE, MAX_PER_PAGE)
    return ListQuery(changed_since, page, per_page)


def _whole_number(params: Mapping[str, str], name: str, default: int, most: int | None) -> int:
    """The whole number from 1 the query value `name` holds (`default` when not sent), at most `most`."""
    text = params.get(name)
    if text is None:
        return default
    number = int(text) if text.isascii() and text.isdigit() and len(text) <= MAX_PAGE_DIGITS else 0
    if number < 1 or (most is not None and number > most):
        upper = f" to {most}" if most is not None else " or more"
        raise BadQuery(f"{name} must be a whole number from 1{upper}, not {text!r}.")
    return number


def page_of[T](records: list[T], query: ListQuery) -> tuple[list[T], bool]:
    """The page of `records` the query asks for, and whether more follow it."""
    start = (query.page - 1) * query.per_page
    end = start + query.per_page
    return records[start:end], len(records) > end


def time_text(moment: datetime) -> str:
    """`moment` as ISO 8601 in UTC, to the microsecond, so a program can send it back as `changed_since`."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def changed_records(state: SystemState, kind: str, changed_since: datetime | None) -> list[Entry]:
    """The entries of `kind` a program reads, changed since a time, each with its `changed_at`: oldest change first, then by key.

    Served through the kit, so manual edits, automatic mode and the data faults apply.
    """
    key = state.served_kind(kind).key
    with state.lock:
        served = state.served(kind, changed_since)
        stamped = [(state.changed_at(kind, str(entry[key])), entry) for entry in served]
    stamped.sort(key=lambda pair: pair[0])  # stable: entries changed at the same time stay in key order
    return [{**entry, "changed_at": time_text(at)} for at, entry in stamped]
