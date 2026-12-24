"""The flow picture placed by Python from the definitions the code declares (dashboard-pages, design decision 9).

Five columns, from source to destination; a box per system, dataset, flow and route, none over
another; a line per step, dashed where a flow only waits for the data; the open work and state of
routes; one flow of its own; and no picture over the most boxes.
"""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from itertools import combinations
from uuid import UUID, uuid4

import pytest
from overview_kit import connector

from fcon_server.dashboard.in_code import Entry, OpenWork
from fcon_server.dashboard.picture import (
    BOX_HEIGHT,
    BOX_WIDTH,
    DATASETS,
    DESTINATIONS,
    FLOWS,
    MOST_BOXES,
    ROUTES,
    SOURCES,
    Box,
    Picture,
    picture_of,
)

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
NO_WORK: Mapping[UUID | None, OpenWork] = {}


def entry(kind: str, name: str, switch: str | None = "on", pause: str | None = None, **definition: object) -> Entry:
    return Entry(uuid4(), kind, name, {"name": name, **definition}, switch, pause)


def a_flow(name: str, *routes: str, connection: str = "shop") -> list[Entry]:
    """A flow of a dataset of its own, read through `connection`, and its routes, each to a connection of its name."""
    return [
        entry("dataset", f"{name}-data", None, source=connector("shop.Orders", connection)),
        entry("flow", name, dataset=f"{name}-data"),
        *(
            entry("route", each, flow=name, dataset=f"{name}-data", destination=connector("w.Out", f"{each}-system"))
            for each in routes
        ),
    ]


def names(picture: Picture, column: int) -> list[str]:
    return [box.name for box in picture.boxes if box.column == column]


def box(picture: Picture, column: int, name: str) -> Box:
    return next(each for each in picture.boxes if each.id == (column, name))


def joined(picture: Picture, left: Box, right: Box) -> list[bool]:
    """Whether each line from one box to the other only waits; empty with no line."""
    at = {(each.x, each.y): each.id for each in picture.boxes}
    half = BOX_HEIGHT // 2
    ends = [
        (at[line.x1 - BOX_WIDTH, line.y1 - half], at[line.x2, line.y2 - half], line.is_wait) for line in picture.lines
    ]
    return [is_wait for from_id, to_id, is_wait in ends if (from_id, to_id) == (left.id, right.id)]


def test_a_flow_goes_from_its_source_to_its_destination():
    picture = picture_of(a_flow("orders", "warehouse"), NO_WORK, NOW)

    by_column = [names(picture, column) for column in range(5)]
    assert by_column == [["shop"], ["orders-data"], ["orders"], ["warehouse"], ["warehouse-system"]]
    assert [(line.x2 > line.x1, line.is_wait) for line in picture.lines] == [(True, False)] * 4


def test_no_box_stands_over_another_and_all_are_inside():
    entries = [each for number in range(12) for each in a_flow(f"flow-{number}", f"r-{number}", f"s-{number}")]

    picture = picture_of(entries, NO_WORK, NOW)

    for one, other in combinations(picture.boxes, 2):
        assert one.x != other.x or abs(one.y - other.y) >= BOX_HEIGHT, (one.name, other.name)
    assert all(box.y >= 0 and box.y + BOX_HEIGHT <= picture.height for box in picture.boxes)


def test_two_flows_of_one_connection_share_its_box():
    picture = picture_of(a_flow("orders", "a") + a_flow("prices", "b"), NO_WORK, NOW)

    assert (names(picture, SOURCES), names(picture, FLOWS)) == (["shop"], ["orders", "prices"])


def test_a_connector_with_no_connection_goes_by_its_own_name():
    route = entry("route", "report", flow="orders", dataset="orders-data", destination=connector("files.CsvFolder"))
    unnamed = entry("dataset", "events", None, source={"described": {}})
    reading = entry("flow", "events-copy", dataset="events")

    picture = picture_of([*a_flow("orders"), route, unnamed, reading], NO_WORK, NOW)

    assert names(picture, DESTINATIONS) == ["CsvFolder"]
    assert box(picture, DESTINATIONS, "CsvFolder").kind == "connector"
    assert names(picture, SOURCES) == ["no source", "shop"]


def test_a_flow_that_waits_for_a_dataset_takes_a_line_that_only_waits():
    lines = entry("dataset", "order-lines", None, source=connector("shop.Lines", "shop"))
    ready = {"datasets": [{"dataset": "orders-data"}, {"dataset": "order-lines"}, {"dataset": "gone"}]}
    report = entry("flow", "report", dataset="orders-data", ready=ready)

    picture = picture_of([*a_flow("orders"), lines, report], NO_WORK, NOW)

    into = box(picture, FLOWS, "report")
    assert joined(picture, box(picture, DATASETS, "order-lines"), into) == [True]
    assert joined(picture, box(picture, DATASETS, "orders-data"), into) == [False]  # read, not only waited for
    assert names(picture, DATASETS) == ["order-lines", "orders-data"]


def test_a_route_shows_whether_it_is_on_its_pause_and_its_open_work():
    until = (NOW + timedelta(hours=1)).isoformat()
    passed = (NOW - timedelta(hours=1)).isoformat()
    of = {"flow": "orders", "dataset": "orders-data"}
    routes = [
        entry("route", "off", "off", **of),
        entry("route", "paused", pause=until, **of),
        entry("route", "resumed", pause=passed, **of),
        entry("route", "running", pause="none", **of),
    ]
    work: Mapping[UUID | None, OpenWork] = {routes[3].id: OpenWork(waiting=1, failed=2)}

    picture = picture_of([*a_flow("orders"), *routes], work, NOW)

    shown = [box(picture, ROUTES, name) for name in ("off", "paused", "resumed", "running")]
    assert [each.is_on for each in shown] == [False, True, True, True]
    assert [each.paused_until is not None for each in shown] == [False, True, False, False]
    assert [each.work.failed for each in shown] == [0, 0, 0, 2]


def test_one_flow_is_drawn_alone_and_every_flow_is_named():
    entries = a_flow("orders", "warehouse") + a_flow("prices", "till")

    picture = picture_of(entries, NO_WORK, NOW, "prices")

    assert (names(picture, FLOWS), names(picture, ROUTES)) == (["prices"], ["till"])
    assert picture.flows == ("orders", "prices")


def test_a_flow_not_in_the_code_draws_nothing():
    picture = picture_of(a_flow("orders", "warehouse"), NO_WORK, NOW, "gone")

    assert (picture.boxes, picture.lines, picture.is_too_big) == ((), (), False)


@pytest.mark.parametrize(("routes", "is_too_big"), [(98, False), (99, True)])
def test_too_many_boxes_are_not_placed(routes: int, is_too_big: bool):
    entries = a_flow("orders", *(f"route-{number}" for number in range(routes)))

    picture = picture_of(entries, NO_WORK, NOW)

    # a source, a dataset, a flow, and a route with its destination each
    assert (picture.is_too_big, len(picture.boxes)) == (is_too_big, 0 if is_too_big else 3 + 2 * routes)
    assert 3 + 2 * 98 <= MOST_BOXES < 3 + 2 * 99
