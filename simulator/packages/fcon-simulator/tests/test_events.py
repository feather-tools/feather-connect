"""Tests of the events a system sent (design decision 8.2 of erp-simulator; task 3.2).

`log_event` keeps an event a system pushed (when, what, the entry's key, the answer it got);
`events()` gives them newest first, the last 200, until a reset. The control API gives them at
`/events` and in the whole state; the page shows a table "Events sent to the hub" on the Sent tab of a system declared with
`sends_events=True` only, refreshed with the other live parts.
"""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi import APIRouter
from fastapi.testclient import TestClient
from shop_system import START, Clock, shop_routes

from fcon_simulator import state as state_module
from fcon_simulator.app import build_app
from fcon_simulator.kit import Event, SimulatedSystem, SystemState

BASE_URL = "http://127.0.0.1:8131"  # where a person reaches the simulator
PUSHED = Event(START, "price.changed", "0000001001", "202 Accepted")


def pushing_routes(state: SystemState) -> APIRouter:
    """The shop's routes, and one that logs the event PUSHED, as a plug-in that pushes would."""
    router = shop_routes(state)

    @router.post("/push")
    async def push() -> None:
        state.log_event(PUSHED)

    return router


@pytest.fixture
def sending(shop: SimulatedSystem, clock: Clock) -> SystemState:
    return SystemState(replace(shop, sends_events=True, routes=pushing_routes), clock=clock)


@pytest.fixture
def client(sending: SystemState, clock: Clock) -> Iterator[TestClient]:
    with TestClient(build_app([sending.system], clock=clock), base_url=BASE_URL) as client:
        yield client


def log_through_the_app(client: TestClient) -> None:
    """Have the app's shop log the event PUSHED, through its own route."""
    assert client.post("/systems/shop/push").status_code == 200


def events_table(html: str) -> Tag | None:
    for candidate in BeautifulSoup(html, "html.parser").find_all("table"):
        if candidate.caption is not None and candidate.caption.get_text(strip=True) == "Events sent to the hub":
            return candidate
    return None


def test_an_event_logged_is_among_the_events(sending: SystemState):
    sending.log_event(PUSHED)

    assert sending.events() == [PUSHED]


def test_the_events_come_newest_first(sending: SystemState):
    later = replace(PUSHED, at=datetime(2027, 2, 1, tzinfo=UTC), key="0000001002")
    sending.log_event(PUSHED)
    sending.log_event(later)

    assert sending.events() == [later, PUSHED]


def test_only_the_last_events_are_kept(sending: SystemState, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(state_module, "MAX_EVENTS", 2)
    sending.reset()  # the log is made anew with the smaller limit
    for key in ("A", "B", "C"):
        sending.log_event(replace(PUSHED, key=key))

    assert [event.key for event in sending.events()] == ["C", "B"]


def test_a_reset_forgets_the_events(sending: SystemState):
    sending.log_event(PUSHED)

    sending.reset()

    assert sending.events() == []


def test_the_control_api_gives_the_events(client: TestClient):
    log_through_the_app(client)

    events = client.get("/api/systems/shop/events").json()

    assert events == {
        "events": [{"at": START.isoformat(), "event": "price.changed", "key": "0000001001", "answer": "202 Accepted"}]
    }


def test_the_whole_state_holds_the_events(client: TestClient):
    log_through_the_app(client)

    assert [event["key"] for event in client.get("/api/systems/shop").json()["events"]] == ["0000001001"]


def test_the_page_shows_the_events_a_system_sent(client: TestClient):
    log_through_the_app(client)

    table = events_table(client.get("/?shop=sent").text)

    assert table is not None
    assert [cell.get_text(strip=True) for cell in table.find_all("th")] == ["When", "Event", "Key", "Answer"]
    cells = [cell.get_text(strip=True) for cell in table.find_all("tr")[1].find_all("td")]
    assert cells == ["08:00:00", "price.changed", "0000001001", "202 Accepted"]


def test_the_events_refresh_on_their_tab(client: TestClient):
    log_through_the_app(client)

    assert events_table(client.get("/fragments/shop/sent").text) is not None


def test_no_events_yet_says_so_across_the_columns(client: TestClient):
    table = events_table(client.get("/?shop=sent").text)

    cell = table.find("td") if table is not None else None
    assert isinstance(cell, Tag) and (cell.get_text(strip=True), cell["colspan"]) == ("Nothing yet.", "4")


def test_a_system_that_sends_no_events_says_so_on_its_sent_tab(shop: SimulatedSystem, clock: Clock):
    with TestClient(build_app([shop], clock=clock), base_url=BASE_URL) as client:
        html = client.get("/?shop=sent").text

    assert events_table(html) is None
    assert "Shop sends no events." in BeautifulSoup(html, "html.parser").get_text()


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("http://hub:8000/inbox/erp-1", "Sent to the hub at http://hub:8000/inbox/erp-1."),
        ("https://user:secret@hub.example/inbox?key=abc", "Sent to the hub at https://hub.example/inbox."),
        (None, "No hub address is set: events are noted here, not sent."),
    ],
    ids=["plain", "secrets-left-off", "none"],
)
def test_the_sent_tab_says_where_the_events_go(sending: SystemState, clock: Clock, address: str | None, shown: str):
    system = replace(sending.system, hub_address=address)
    with TestClient(build_app([system], clock=clock), base_url=BASE_URL) as client:
        html = client.get("/?shop=sent").text

    assert shown in " ".join(BeautifulSoup(html, "html.parser").get_text().split())
    assert "secret" not in html
