"""The flow picture (R7.2; dashboard-pages, design decision 9): sources, datasets, flows, routes and destinations, in five columns.

Drawn from the definitions the code declares now: a dataset's source and a route's destination are
their connections (each row's, for a dataset read from a table of slices), or the connector's own
name when it uses none. A flow that waits for a dataset's data takes a line from it too. The boxes
are placed here, in Python, with no database: rows in the flows' order, each box beside the middle of what it leads to,
and none over another. More than `MOST_BOXES` are not placed; the page asks to pick a flow.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from fcon_server.catalog.known_settings import Kind
from fcon_server.connections.named import connection_of, connector_of, uses
from fcon_server.dashboard.in_code import Entry, OpenWork, entries_in_code, open_work
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

type BoxKind = Literal["connection", "connector", "dataset", "flow", "route"]

MOST_BOXES = 200
COLUMNS = ("Sources", "Datasets", "Flows", "Routes", "Destinations")
SOURCES, DATASETS, FLOWS, ROUTES, DESTINATIONS = range(len(COLUMNS))
BOX_WIDTH, BOX_HEIGHT = 176, 44
_COLUMN_STEP, _ROW_STEP, _TOP = 216, 56, 28  # from one column to the next, one row to the next, and under the titles


@dataclass(frozen=True)
class Box:
    """A box: what it stands for, its column, whether it is on, a route's pause and open work, and where it is placed."""

    column: int
    kind: BoxKind
    name: str
    is_on: bool = True
    paused_until: datetime | None = None
    work: OpenWork = field(default_factory=OpenWork)
    x: int = 0
    y: int = 0

    @property
    def id(self) -> tuple[int, str]:
        """What tells the box apart: a connection may be both a source and a destination."""
        return self.column, self.name


@dataclass(frozen=True)
class Line:
    """A line between two boxes, from the right side of one to the left side of the other; `is_wait` when a flow only waits for the data."""

    x1: int
    y1: int
    x2: int
    y2: int
    is_wait: bool = False


@dataclass(frozen=True)
class Picture:
    """The boxes placed and their lines, the size they take, every flow's name, and whether there are too many to place."""

    boxes: tuple[Box, ...]
    lines: tuple[Line, ...]
    width: int
    height: int
    flows: tuple[str, ...]
    is_too_big: bool = False


@dataclass(frozen=True)
class _Drawn:
    """The boxes, not placed yet, by what tells each apart, and the lines between them, each with whether it only waits."""

    boxes: dict[tuple[int, str], Box] = field(default_factory=dict[tuple[int, str], Box])
    links: dict[tuple[tuple[int, str], tuple[int, str]], bool] = field(
        default_factory=dict[tuple[tuple[int, str], tuple[int, str]], bool]
    )

    def link(self, left: Box, right: Box, *, is_wait: bool = False) -> None:
        """Keeps both boxes and the line between them; a line that carries data wins one that only waits."""
        self.boxes.setdefault(left.id, left)
        self.boxes.setdefault(right.id, right)
        self.links[left.id, right.id] = self.links.get((left.id, right.id), True) and is_wait


def _systems(column: int, entry: Entry) -> list[Box]:
    """The boxes of the systems an entry reads from or writes to: its connections, or its connector's own name."""
    found: list[Box] = []
    for use in uses(entry.name, entry.definition):
        connector = connector_of(use.definition)
        connection = connection_of(use.definition)
        if connection is not None:
            found.append(Box(column, "connection", connection))
        elif connector is not None:
            found.append(Box(column, "connector", str(connector.get("class", "")).rpartition(".")[2] or "no source"))
    return found


def _waited_for(flow: Entry) -> list[str]:
    """The datasets the flow waits for before it starts, by name."""
    # Any: the catalog's own JSON, written by `fcon_sdk.catalog`
    ready = cast(dict[str, Any], flow.definition.get("ready") or {})
    return [str(each["dataset"]) for each in cast(list[dict[str, Any]], ready.get("datasets", []))]


def _add_flow(drawn: _Drawn, flow: Entry, datasets: Mapping[str, Entry]) -> None:
    """Adds the flow, the dataset it reads and those it waits for, and their sources; none the code no longer declares."""
    box = Box(FLOWS, "flow", flow.name, flow.is_on)
    drawn.boxes[box.id] = box
    reads = [] if flow.dataset is None else [(flow.dataset, False)]
    for name, is_wait in reads + [(each, True) for each in _waited_for(flow)]:
        if name in datasets:
            dataset = Box(DATASETS, "dataset", name)
            for source in _systems(SOURCES, datasets[name]):
                drawn.link(source, dataset)
            drawn.link(dataset, box, is_wait=is_wait)


def _drawn(entries: Sequence[Entry], work: Mapping[UUID | None, OpenWork], now: datetime, flow: str | None) -> _Drawn:
    """The boxes and lines of every flow, or of the one named `flow`."""
    drawn = _Drawn()
    datasets = {each.name: each for each in entries if each.kind == Kind.DATASET}
    for each in entries:
        if each.kind == Kind.FLOW and flow in (None, each.name):
            _add_flow(drawn, each, datasets)
    for route in (each for each in entries if each.kind == Kind.ROUTE):
        of_flow = drawn.boxes.get((FLOWS, str(route.definition.get("flow"))))
        if of_flow is not None:
            own_work = work.get(route.id, OpenWork())
            box = Box(ROUTES, "route", route.name, route.is_on, route.paused_until(now), own_work)
            drawn.link(of_flow, box)
            for destination in _systems(DESTINATIONS, route):
                drawn.link(box, destination)
    return drawn


def _placed(drawn: _Drawn) -> dict[tuple[int, str], Box]:
    """Every box placed: a flow's routes under each other, then each column beside the middle of what it leads to or comes from.

    The flows' order, by name, decides the rows, so lines cross little.
    """
    rows = {box_id: row for row, box_id in enumerate(_by_flow(drawn))}
    middles: dict[tuple[int, str], float] = {box_id: float(row) for box_id, row in rows.items()}
    placed: dict[tuple[int, str], Box] = {}
    for column, beside in (
        (ROUTES, None),
        (FLOWS, ROUTES),
        (DATASETS, FLOWS),
        (SOURCES, DATASETS),
        (DESTINATIONS, ROUTES),
    ):
        wanted: list[tuple[float, tuple[int, str]]] = []
        for box_id in (each for each in drawn.boxes if each[0] == column):
            near = [] if beside is None else [middles[other] for other in _linked(drawn, box_id) if other[0] == beside]
            wanted.append((sum(near) / len(near) if near else middles.get(box_id, 0.0), box_id))
        last = -1.0
        for middle, box_id in sorted(wanted):
            row = max(middle, last + 1)
            last = middles[box_id] = row
            x, y = column * _COLUMN_STEP, _TOP + round(row * _ROW_STEP)
            placed[box_id] = replace(drawn.boxes[box_id], x=x, y=y)
    return placed


def _by_flow(drawn: _Drawn) -> list[tuple[int, str]]:
    """The routes, flow by flow; a flow with no route takes a row of its own."""
    ordered: list[tuple[int, str]] = []
    for flow in sorted(each for each in drawn.boxes if each[0] == FLOWS):
        ordered += sorted(other for other in _linked(drawn, flow) if other[0] == ROUTES) or [flow]
    return ordered


def _linked(drawn: _Drawn, box_id: tuple[int, str]) -> list[tuple[int, str]]:
    """The boxes a line joins to this one."""
    return [right if left == box_id else left for left, right in drawn.links if box_id in (left, right)]


def _line(left: Box, right: Box, *, is_wait: bool) -> Line:
    """The line between two boxes placed."""
    half = BOX_HEIGHT // 2
    return Line(left.x + BOX_WIDTH, left.y + half, right.x, right.y + half, is_wait)


def picture_of(
    entries: Sequence[Entry], work: Mapping[UUID | None, OpenWork], now: datetime, flow: str | None = None
) -> Picture:
    """The picture of every flow of `entries`, or of the one named `flow`, at `now`."""
    flows = tuple(each.name for each in entries if each.kind == Kind.FLOW)
    drawn = _drawn(entries, work, now, flow)
    width = (len(COLUMNS) - 1) * _COLUMN_STEP + BOX_WIDTH
    if len(drawn.boxes) > MOST_BOXES:
        return Picture((), (), width, 0, flows, is_too_big=True)
    placed = _placed(drawn)
    lines = tuple(_line(placed[left], placed[right], is_wait=is_wait) for (left, right), is_wait in drawn.links.items())
    height = max((box.y + BOX_HEIGHT for box in placed.values()), default=0) + 1
    return Picture(tuple(placed[each] for each in sorted(placed)), lines, width, height, flows)


def picture(store: Store, caller: Caller, now: datetime, flow: str | None = None) -> Picture:
    """The flow picture at `now`, of every flow or of the one named `flow`; for anyone who may see the overview."""
    require(store, caller, Action.SEE_OVERVIEW)
    with store.transaction(caller.context) as tx:
        return picture_of(entries_in_code(tx), open_work(tx), now, flow)
