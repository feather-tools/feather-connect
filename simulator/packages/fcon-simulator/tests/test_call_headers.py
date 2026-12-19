"""Tests of the headers a system's call log keeps (design decision 8.1 of erp-simulator; task 3.1).

A system declared with `call_headers` keeps each named request header's value on each call, cut to
200 characters and empty when not sent; the control API gives them as `headers`, and the page's
calls table has a column per header. A system without it is unchanged.
"""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.app import build_app
from fcon_simulator.kit import SimulatedSystem, SystemState

SOURCE = "X-Fcon-Source"
PRODUCTS = "/systems/shop/products"
BASE_URL = "http://127.0.0.1:8131"  # where a person reaches the simulator


@pytest.fixture
def client(shop: SimulatedSystem, clock: Clock) -> Iterator[TestClient]:
    with TestClient(build_app([replace(shop, call_headers=(SOURCE,))], clock=clock), base_url=BASE_URL) as client:
        yield client


def calls_table(client: TestClient) -> Tag:
    soup = BeautifulSoup(client.get("/?shop=received").text, "html.parser")
    for candidate in soup.find_all("table"):
        if candidate.caption is not None and candidate.caption.get_text(strip=True) == "Calls received, newest first":
            return candidate
    raise AssertionError("no calls table")


def test_a_call_keeps_the_value_of_each_header_the_system_names(shop: SimulatedSystem):
    state = SystemState(replace(shop, call_headers=(SOURCE,)))

    TestClient(state.system.app(state)).get("/products", headers={SOURCE: "product-feed"})

    assert state.calls()[0].headers == {SOURCE: "product-feed"}


def test_a_header_not_sent_is_kept_empty(shop: SimulatedSystem):
    state = SystemState(replace(shop, call_headers=(SOURCE,)))

    TestClient(state.system.app(state)).get("/products")

    assert state.calls()[0].headers == {SOURCE: ""}


def test_a_long_header_value_is_cut_to_200_characters(shop: SimulatedSystem):
    state = SystemState(replace(shop, call_headers=(SOURCE,)))

    TestClient(state.system.app(state)).get("/products", headers={SOURCE: "x" * 300})

    assert state.calls()[0].headers[SOURCE] == "x" * 200


def test_a_system_naming_no_header_keeps_none(state: SystemState):
    TestClient(state.system.app(state)).get("/products", headers={SOURCE: "product-feed"})

    assert state.calls()[0].headers == {}


def test_the_control_api_gives_each_call_its_headers(client: TestClient):
    client.get(PRODUCTS, headers={SOURCE: "product-feed"})

    calls = client.get("/api/systems/shop/calls").json()["calls"]

    assert calls[0]["headers"] == {SOURCE: "product-feed"}


def test_the_control_api_gives_no_headers_for_a_system_naming_none(shop: SimulatedSystem, clock: Clock):
    with TestClient(build_app([shop], clock=clock), base_url=BASE_URL) as client:
        client.get(PRODUCTS, headers={SOURCE: "product-feed"})
        calls = client.get("/api/systems/shop/calls").json()["calls"]

    assert "headers" not in calls[0]


def test_the_calls_table_has_a_column_per_header(client: TestClient):
    client.get(PRODUCTS, headers={SOURCE: "product-feed"})

    calls = calls_table(client)

    assert [cell.get_text(strip=True) for cell in calls.find_all("th")] == ["When", "Call", SOURCE, "Answer", "Time"]
    first = calls.find_all("tr")[1]
    assert [cell.get_text(strip=True) for cell in first.find_all("td")][1:3] == ["GET /products", "product-feed"]


def test_an_empty_calls_table_says_so_across_its_header_columns_too(client: TestClient):
    cell = calls_table(client).find("td")

    assert isinstance(cell, Tag) and (cell.get_text(strip=True), cell["colspan"]) == ("Nothing yet.", "5")
