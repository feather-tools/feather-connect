"""Key paging: how a stream reads what changed, and lists everything, page by page, never by `$skip` (design 3).

A page is one query of `TOP` rows (SAP's next pages followed). A read by change time asks the
rows changed at or after its start, ordered by change time and key; after a full page whose last
row shows the millisecond `t`, it reads every row of `[t, t + 1 ms)` by key, then what changed
from `t + 1 ms`, so rows sharing one change time, however fine, never loop. A list asks every row
by key, then after the last key read. Each query starts with the stream's own clauses.
`blocks` makes a source's blocks of the pages: each at the position the source gives a page (its
last row's change time, `last_change`, for a read by change time), the last one `last=True`, one
even for an empty read. `held_blocks` does so for a read not ordered by change: the hub may seal
a long read part way at its last block's position, so every block but the last stays where the
read started, and only the last gives the new position (design decision 3c).
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.values import literal, time_literal, time_of, time_or_none
from fcon_sdk.changes import Block, Record
from fcon_sdk.values import Position

TOP = 200  # rows a page asks for
CHANGE_TIME = "LastChangeDateTime"  # SAP's change time, which each stream is read by
OVERLAP = timedelta(minutes=10)  # each read by change time starts this long before the last one stopped
TIME_ZONE_DAY = timedelta(days=1)  # SAP counts days in its own time zone, at most a day off UTC's
MILLISECOND = timedelta(milliseconds=1)  # the finest time SAP's JSON shows


@dataclass(frozen=True)
class EntitySet:
    """What a stream reads: the entity set's path, its key field, what it expands, its own `$filter` clauses."""

    path: str
    key_field: str
    expand: str = ""
    filters: tuple[str, ...] = ()

    def query(self, clauses: tuple[str, ...], order: str) -> dict[str, str]:
        """The query options of one page: `TOP` rows, the stream's clauses and `clauses`, ordered by `order`."""
        query = {"$top": str(TOP), "$orderby": order}
        if wanted := " and ".join((*self.filters, *clauses)):
            query["$filter"] = wanted
        if self.expand:
            query["$expand"] = self.expand
        return query


def changed_since(client: ODataClient, entity_set: EntitySet, pos: str) -> Iterator[list[Row]]:
    """The non-empty pages of rows changed since `pos` (an ISO time) less `OVERLAP`, by change time and key.

    SAP keeps times finer than the millisecond it shows, so after a full page whose last row shows
    the millisecond `t`, the rows of `[t, t + 1 ms)` are read whole by key, then the read goes on
    from `t + 1 ms`: rows sharing one time never loop (design decision 3c).
    """
    order = f"{CHANGE_TIME},{entity_set.key_field}"
    clauses = (f"{CHANGE_TIME} ge {time_literal(datetime.fromisoformat(pos) - OVERLAP)}",)
    while True:
        page = client.rows(entity_set.path, entity_set.query(clauses, order))
        if page:
            yield page
        if len(page) < TOP:
            return
        shown = time_of(page[-1][CHANGE_TIME], CHANGE_TIME)
        next_millisecond = shown + MILLISECOND
        yield from by_key(
            client,
            entity_set,
            (f"{CHANGE_TIME} ge {time_literal(shown)}", f"{CHANGE_TIME} lt {time_literal(next_millisecond)}"),
        )
        clauses = (f"{CHANGE_TIME} ge {time_literal(next_millisecond)}",)


def made_since(entity_set: EntitySet, at: str) -> EntitySet:
    """The rows made since the day before `at` (an ISO time) less ten minutes: SAP counts days in its own time zone."""
    day = (datetime.fromisoformat(at) - OVERLAP).astimezone(UTC).date() - TIME_ZONE_DAY
    made = f"CreationDate ge datetime'{day.isoformat()}T00:00:00'"
    return replace(entity_set, filters=(*entity_set.filters, made))


def by_key(client: ODataClient, entity_set: EntitySet, clauses: tuple[str, ...] = ()) -> Iterator[list[Row]]:
    """The non-empty pages of every row `clauses` asks (every row unless given), by key."""
    after: tuple[str, ...] = ()
    while True:
        page = client.rows(entity_set.path, entity_set.query((*clauses, *after), entity_set.key_field))
        if page:
            yield page
        if len(page) < TOP:
            return
        after = (f"{entity_set.key_field} gt {literal(str(page[-1][entity_set.key_field]))}",)


def blocks(
    pages: Iterator[list[Row]], record: Callable[[Row], Record], pos: Position, *, at: Callable[[list[Row]], Position]
) -> Iterator[Block]:
    """A block of records per page, at the position `at` gives the page, the last `last=True`; for no page, one at `pos`."""
    held: list[Row] | None = None
    for page in pages:
        if held is not None:
            yield Block([record(row) for row in held], at(held), last=False)
        held = page
    if held is None:
        yield Block([], pos, last=True)
    else:
        yield Block([record(row) for row in held], at(held), last=True)


def held_blocks(
    pages: Iterator[list[Row]], record: Callable[[Row], Record], before: Position, after: Callable[[], Position]
) -> Iterator[Block]:
    """A block of records per page at `before`, the last `last=True` at `after()`, asked once every page is read."""
    held: list[Row] = []
    for page in pages:
        if held:
            yield Block([record(row) for row in held], before, last=False)
        held = page
    yield Block([record(row) for row in held], after(), last=True)


class LatestChange:
    """The greatest change time among the rows seen, a first read's new position: none until a row has one."""

    def __init__(self) -> None:
        self.latest: datetime | None = None

    def seen(self, page: list[Row]) -> list[Row]:
        """The page, its rows' change times noted."""
        for row in page:
            changed = time_or_none(row.get(CHANGE_TIME), CHANGE_TIME)
            if changed is not None and (self.latest is None or changed > self.latest):
                self.latest = changed
        return page

    def until(self, began: datetime) -> str | None:
        """The greatest change time seen, but never after the read `began`, as an ISO time; None when no row had one.

        A row the read had passed may change before it ends: the next read finds it, starting before then.
        """
        return None if self.latest is None else min(self.latest, began).isoformat()


def placed(at: str | None, of: str) -> Position:
    """A stream's position: the ISO time it is read up to, and what was read (`of`: the condition type, the language)."""
    return None if at is None else {"at": at, "of": of}


def resumed(pos: Position, of: str) -> str | None:
    """The ISO time a read of `of` goes on from; None, to read everything, the first time or when `pos` is of another `of`.

    When an operator changes what a side reads, what changed since the last read misses all that did not.
    """
    return cast(str, pos["at"]) if isinstance(pos, dict) and pos.get("of") == of else None


def last_change(page: list[Row]) -> str:
    """A page's position in a read by change time: its last row's change time, an ISO time."""
    return time_of(page[-1][CHANGE_TIME], CHANGE_TIME).isoformat()


def nowhere(_page: list[Row]) -> Position:
    """A page's position in a list of everything: none."""
    return None
