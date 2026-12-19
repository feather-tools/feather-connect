"""Tests of the control API (fcon_simulator.api, fcon_simulator.control, design decision 6).

A test drives every simulated system through it: mode, rounds, failure scenarios, entries, what
was sent, the calls, reset. Also the app's own answers: readiness, health, and the guards every
answer passes (design decision 7, Threats; tasks 3.4).
"""

import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.app import build_app
from fcon_simulator.guards import MAX_BODY_BYTES
from fcon_simulator.system import SimulatedSystem

PRODUCTS = "/systems/shop/products"
SHOP = "/api/systems/shop"
WAIT_S = 5.0
BASE_URL = "http://127.0.0.1:8131"  # where a person reaches the simulator


@pytest.fixture
def client(shop: SimulatedSystem, clock: Clock) -> Iterator[TestClient]:
    with TestClient(build_app([shop], seed=131, clock=clock), base_url=BASE_URL) as client:
        yield client


def product_names(client: TestClient) -> list[str]:
    return [product["name"] for product in client.get(PRODUCTS).json()["products"]]


def codes(client: TestClient) -> list[str]:
    return [product["code"] for product in client.get(SHOP).json()["serves"]["products"]]


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + WAIT_S
    while not condition():
        assert time.monotonic() < deadline, f"not within {WAIT_S} s"
        time.sleep(0.05)


# -- the app's own answers -----------------------------------------------------


def test_the_app_says_it_is_ready(client: TestClient):
    assert (client.get("/readyz").status_code, client.get("/readyz").json()) == (200, {"status": "ready"})


def test_the_app_says_it_is_running(client: TestClient):
    assert client.get("/healthz").json() == {"status": "running"}


@pytest.mark.parametrize("path", ["/readyz", SHOP, PRODUCTS, "/api/systems/nowhere"])
def test_every_answer_carries_the_content_policy(client: TestClient, path: str):
    headers = client.get(path).headers

    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert (headers["x-content-type-options"], headers["x-frame-options"]) == ("nosniff", "DENY")


def test_a_change_sent_from_another_site_is_refused(client: TestClient):
    answer = client.post(f"{SHOP}/reset", json={}, headers={"Origin": "https://elsewhere.example"})

    assert (answer.status_code, answer.json()) == (403, {"detail": "A change sent from another site is refused."})


def test_a_change_sent_from_the_simulator_own_page_is_taken(client: TestClient):
    answer = client.post(f"{SHOP}/reset", json={}, headers={"Origin": BASE_URL})

    assert answer.status_code == 200


def test_a_read_from_another_site_is_answered(client: TestClient):
    assert client.get(SHOP, headers={"Origin": "https://elsewhere.example"}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8131", "127.0.0.1.evil.example", ""])
def test_a_request_to_a_host_the_simulator_does_not_answer_at_is_refused(client: TestClient, host: str):
    answer = client.get(SHOP, headers={"Host": host})

    assert (answer.status_code, answer.text) == (400, "The simulator answers only at its own host names.")


@pytest.mark.parametrize("host", ["127.0.0.1:8131", "localhost:8131", "LocalHost", "[::1]:8131", "[::1]"])
def test_a_request_to_this_machine_is_answered(client: TestClient, host: str):
    assert client.get(SHOP, headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["simulator:8131", "simulator"])
def test_a_request_to_a_host_name_the_app_was_given_is_answered(shop: SimulatedSystem, clock: Clock, host: str):
    with TestClient(build_app([shop], clock=clock, hosts=("simulator",)), base_url=BASE_URL) as client:
        assert client.get(SHOP, headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("given", ["::", "", "[::]"])
@pytest.mark.parametrize("host", [":8131", ""])
def test_an_ipv6_or_empty_host_setting_lets_no_empty_host_name_through(
    shop: SimulatedSystem, clock: Clock, given: str, host: str
):
    with TestClient(build_app([shop], clock=clock, hosts=(given,)), base_url=BASE_URL) as client:
        assert client.get(SHOP, headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("given", ["::", "[::]"])
def test_an_ipv6_host_setting_with_or_without_brackets_is_answered(shop: SimulatedSystem, clock: Clock, given: str):
    with TestClient(build_app([shop], clock=clock, hosts=(given,)), base_url=BASE_URL) as client:
        assert client.get(SHOP, headers={"Host": "[::]:8131"}).status_code == 200


TOO_LARGE = {"detail": f"A request body may hold at most {MAX_BODY_BYTES} bytes."}


@pytest.mark.parametrize("path", [f"{SHOP}/reset", "/systems/shop/orders/A-1"])
def test_a_body_declared_larger_than_the_cap_is_refused_before_it_is_read(client: TestClient, path: str):
    answer = client.request("PUT" if "orders" in path else "POST", path, content=b"x" * (MAX_BODY_BYTES + 1))

    assert (answer.status_code, answer.json()) == (413, TOO_LARGE)
    assert answer.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [f"{SHOP}/reset", "/systems/shop/orders/A-1"])
def test_a_body_streamed_past_the_cap_is_refused(client: TestClient, path: str):
    chunks = (b"x" * 65536 for _ in range(MAX_BODY_BYTES // 65536 + 1))

    answer = client.request("PUT" if "orders" in path else "POST", path, content=chunks)

    assert "content-length" not in answer.request.headers
    assert (answer.status_code, answer.json()) == (413, TOO_LARGE)


def test_a_body_at_the_cap_reaches_the_system(client: TestClient):
    answer = client.put("/systems/shop/orders/A-1", content=b" " * MAX_BODY_BYTES)

    assert answer.status_code != 413


# -- systems -------------------------------------------------------------------


def test_the_api_lists_the_running_systems(client: TestClient):
    assert client.get("/api/systems").json() == [
        {"name": "shop", "title": "Shop", "address": "/systems/shop/", "mode": "manual"}
    ]


def test_a_system_state_holds_its_mode_scenarios_entries_received_and_calls(client: TestClient):
    state = client.get(SHOP).json()

    assert state["automatic"] == {"interval_seconds": 5.0, "adds": 1, "changes": 1, "deletes": 0}
    assert state["scenarios"][4] == {
        "name": "call-limit-reached",
        "label": "Call limit reached",
        "description": "429, with Retry-After 60 seconds",
        "on": False,
        "share": 100,
    }
    assert state["flaky"] is True
    assert state["serves"]["products"][0] == {"code": "P-1", "name": "Kettle", "price": "30.00"}
    assert (state["received"], state["calls"]) == ({"orders": []}, [])


def test_a_system_that_is_not_running_is_not_found(client: TestClient):
    answer = client.get("/api/systems/erp")

    assert answer.status_code == 404
    assert answer.json()["detail"] == "No simulated system 'erp' is running: the running ones are shop."


# -- mode and rounds -------------------------------------------------------------


def test_automatic_mode_adds_products_at_the_interval(client: TestClient):
    client.put(f"{SHOP}/mode", json={"mode": "automatic", "interval_seconds": 0.1, "adds": 2, "changes": 0,
                                       "deletes": 0})  # fmt: skip

    wait_until(lambda: len(codes(client)) >= 6)


def test_back_in_manual_mode_the_products_stay_as_they_are(client: TestClient):
    client.put(f"{SHOP}/mode", json={"mode": "automatic", "interval_seconds": 0.1, "adds": 2})
    wait_until(lambda: len(codes(client)) >= 4)

    answer = client.put(f"{SHOP}/mode", json={"mode": "manual"})
    stopped_at = codes(client)
    time.sleep(0.3)  # three intervals: no round may come

    assert answer.json()["mode"] == "manual"
    assert codes(client) == stopped_at


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"mode": "sometimes"}, "The mode is manual or automatic, not 'sometimes'."),
        ({}, "The mode is manual or automatic, not None."),
        ({"mode": "automatic", "interval_seconds": "soon"}, "The interval must be a number of seconds, not 'soon'."),
        ({"mode": "automatic", "interval_seconds": True}, "The interval must be a number of seconds, not True."),
        ({"mode": "automatic", "interval_seconds": 0}, "The interval must be from 0.1 to 3600 seconds, not 0.0."),
        (
            {"mode": "manual", "interval_seconds": int("9" * 4000)},
            "The interval must be a number of seconds, not a number that large.",
        ),
        ({"mode": "automatic", "adds": 1.5}, "The adds per round must be a whole number, not 1.5."),
        ({"mode": "automatic", "adds": "-1"}, "The adds per round must be from 0 to 1000, not -1."),
        ({"mode": "automatic", "adds": "\u00b2"}, "The adds per round must be a whole number, not '\u00b2'."),
    ],
    ids=[
        "unknown-mode",
        "no-mode",
        "word-interval",
        "boolean-interval",
        "zero-interval",
        "huge-interval",
        "fraction",
        "negative",
        "superscript-digit",
    ],
)
def test_a_mode_out_of_range_is_refused(client: TestClient, body: dict[str, object], says: str):
    answer = client.put(f"{SHOP}/mode", json=body)

    assert (answer.status_code, answer.json()) == (422, {"detail": says})


def test_a_mix_given_as_text_is_read_as_numbers(client: TestClient):
    answer = client.put(f"{SHOP}/mode", json={"mode": "manual", "interval_seconds": "2.5", "adds": "3"})

    assert answer.json()["automatic"] == {"interval_seconds": 2.5, "adds": 3, "changes": 1, "deletes": 0}


def test_rounds_made_now_change_the_products_with_the_mix_set(client: TestClient):
    client.put(f"{SHOP}/mode", json={"mode": "manual", "adds": 2, "changes": 0})

    client.post(f"{SHOP}/automatic/rounds", json={"rounds": 3})

    assert len(codes(client)) == 8


@pytest.mark.parametrize("rounds", [0, 1001, "many", "--5", "\u00b2"])
def test_rounds_out_of_range_are_refused(client: TestClient, rounds: object):
    answer = client.post(f"{SHOP}/automatic/rounds", json={"rounds": rounds})

    assert answer.status_code == 422
    assert answer.json()["detail"].startswith("The rounds must be")


def test_the_same_seed_makes_the_same_products(client: TestClient):
    client.post(f"{SHOP}/reset", json={"seed": 7})
    client.post(f"{SHOP}/automatic/rounds", json={"rounds": 3})
    first = client.get(PRODUCTS).json()

    client.post(f"{SHOP}/reset", json={"seed": 7})
    client.post(f"{SHOP}/automatic/rounds", json={"rounds": 3})

    assert client.get(PRODUCTS).json() == first


@pytest.mark.parametrize("seed", ["seven", "--5", "9" * 5000], ids=["word", "two-minus-signs", "too-many-digits"])
def test_a_seed_that_is_not_a_whole_number_is_refused(client: TestClient, seed: str):
    assert client.post(f"{SHOP}/reset", json={"seed": seed}).status_code == 422


def test_a_reset_without_a_body_uses_the_seed_the_app_started_with(client: TestClient):
    client.delete(f"{SHOP}/entries/products/P-1")

    answer = client.post(f"{SHOP}/reset")

    assert answer.json()["serves"]["products"][0]["name"] == "Kettle"


def test_a_reset_stops_automatic_mode(client: TestClient):
    client.put(f"{SHOP}/mode", json={"mode": "automatic", "interval_seconds": 0.1})

    assert client.post(f"{SHOP}/reset", json={}).json()["mode"] == "manual"


# -- failure scenarios -----------------------------------------------------------


def test_a_scenario_switched_on_answers_a_program_with_it(client: TestClient):
    client.put(f"{SHOP}/scenarios/call-limit-reached", json={"on": True, "share": 100})

    assert client.get(PRODUCTS).status_code == 429


def test_a_scenario_switched_off_lets_the_program_through_again(client: TestClient):
    client.put(f"{SHOP}/scenarios/call-limit-reached", json={"on": True, "share": 100})

    answer = client.put(f"{SHOP}/scenarios/call-limit-reached", json={"on": False, "share": 100})

    assert client.get(PRODUCTS).status_code == 200
    assert answer.json()["scenarios"][4]["on"] is False


@pytest.mark.parametrize(
    ("body", "status", "says"),
    [
        ({"on": "yes", "share": 100}, 422, "On must be true or false, not 'yes'."),
        ({"on": True, "share": 0}, 422, "The share must be from 1 to 100 per cent of calls, not 0."),
        ({"on": True}, 200, None),
        ({"on": True, "share": "--1"}, 422, "The share must be a whole number, not '--1'."),
    ],
    ids=["not-a-flag", "no-share", "share-left-as-it-was", "two-minus-signs"],
)
def test_a_scenario_setting_is_checked(client: TestClient, body: dict[str, object], status: int, says: str | None):
    answer = client.put(f"{SHOP}/scenarios/refused-call", json=body)

    assert answer.status_code == status
    assert says is None or answer.json() == {"detail": says}


def test_a_scenario_that_is_not_there_is_not_found(client: TestClient):
    assert client.put(f"{SHOP}/scenarios/flood", json={"on": True}).status_code == 404


# -- every scenario at once, and the flaky calls switch ------------------------------


def settings(state: dict[str, object]) -> set[tuple[bool, int]]:
    scenarios = state["scenarios"]
    assert isinstance(scenarios, list)
    return {(scenario["on"], scenario["share"]) for scenario in scenarios}  # pyright: ignore[reportUnknownVariableType]


def test_every_scenario_is_switched_on_for_one_share(client: TestClient):
    answer = client.put(f"{SHOP}/scenarios", json={"on": True, "share": 25})

    assert (answer.status_code, settings(answer.json())) == (200, {(True, 25)})


def test_every_scenario_switched_off_keeps_its_share(client: TestClient):
    client.put(f"{SHOP}/scenarios/failed-call", json={"on": True, "share": 30})

    state = client.put(f"{SHOP}/scenarios", json={"on": False}).json()

    assert settings(state) == {(False, 100), (False, 30)}


def test_one_share_for_all_leaves_each_switch_as_it_was(client: TestClient):
    client.put(f"{SHOP}/scenarios/failed-call", json={"on": True})

    state = client.put(f"{SHOP}/scenarios", json={"share": 40}).json()

    assert settings(state) == {(False, 40), (True, 40)}


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({}, "Say whether to switch every failure scenario on or off (on), or the share for all (share)."),
        ({"share": 0}, "The share must be from 1 to 100 per cent of calls, not 0."),
        ({"on": "yes"}, "On must be true or false, not 'yes'."),
    ],
    ids=["nothing-given", "share-out-of-range", "not-a-flag"],
)
def test_every_scenario_at_once_is_checked(client: TestClient, body: dict[str, object], says: str):
    answer = client.put(f"{SHOP}/scenarios", json=body)

    assert (answer.status_code, answer.json()) == (422, {"detail": says})
    assert settings(client.get(SHOP).json()) == {(False, 100)}


def test_flaky_calls_off_answer_a_program_though_a_scenario_is_on(client: TestClient):
    client.put(f"{SHOP}/scenarios/failed-call", json={"on": True, "share": 100})

    state = client.put(f"{SHOP}/flaky", json={"on": False}).json()

    assert client.get(PRODUCTS).status_code == 200
    assert state["flaky"] is False
    assert (True, 100) in settings(state)


def test_flaky_calls_on_again_apply_the_scenarios_as_they_were(client: TestClient):
    client.put(f"{SHOP}/scenarios/failed-call", json={"on": True, "share": 100})
    client.put(f"{SHOP}/flaky", json={"on": False})

    client.put(f"{SHOP}/flaky", json={"on": True})

    assert client.get(PRODUCTS).status_code == 500


def test_the_flaky_calls_switch_takes_only_true_or_false(client: TestClient):
    answer = client.put(f"{SHOP}/flaky", json={"on": "off"})

    assert (answer.status_code, answer.json()) == (422, {"detail": "On must be true or false, not 'off'."})


def test_a_reset_switches_the_flaky_calls_back_on(client: TestClient):
    client.put(f"{SHOP}/flaky", json={"on": False})

    assert client.post(f"{SHOP}/reset", json={}).json()["flaky"] is True


# -- a system's description of its API -------------------------------------------------


def test_a_system_description_of_its_api_is_served_as_its_module_ships_it(
    shop: SimulatedSystem, clock: Clock, tmp_path: Path
):
    document = tmp_path / "openapi.json"
    document.write_text('{"openapi": "3.1.0", "paths": {}}', encoding="utf-8")

    with TestClient(build_app([replace(shop, api_description=document)], clock=clock), base_url=BASE_URL) as client:
        answer = client.get(f"{SHOP}/openapi.json")

    assert (answer.status_code, answer.headers["content-type"]) == (200, "application/json")
    assert answer.json() == {"openapi": "3.1.0", "paths": {}}


def test_reading_the_description_is_not_a_call_to_the_system(shop: SimulatedSystem, clock: Clock, tmp_path: Path):
    document = tmp_path / "openapi.json"
    document.write_text('{"openapi": "3.1.0", "paths": {}}', encoding="utf-8")

    with TestClient(build_app([replace(shop, api_description=document)], clock=clock), base_url=BASE_URL) as client:
        client.put(f"{SHOP}/scenarios/failed-call", json={"on": True})
        answer = client.get(f"{SHOP}/openapi.json")
        calls = client.get(f"{SHOP}/calls").json()["calls"]

    assert (answer.status_code, calls) == (200, [])


def test_a_system_without_a_description_of_its_api_has_none_to_serve(client: TestClient):
    answer = client.get(f"{SHOP}/openapi.json")

    assert (answer.status_code, answer.json()) == (404, {"detail": "Shop has no description of its API."})


# -- entries, what was sent, calls -------------------------------------------------


def test_an_added_entry_is_read_by_a_program(client: TestClient):
    answer = client.post(f"{SHOP}/entries/products", json={"code": "P-9", "name": "Stapler", "price": "8"})

    assert (answer.status_code, answer.json()["price"]) == (201, "8.00")
    assert "Stapler" in product_names(client)


def test_an_entry_whose_key_is_taken_is_refused_as_a_conflict(client: TestClient):
    answer = client.post(f"{SHOP}/entries/products", json={"code": "P-1", "name": "Lamp", "price": "8"})

    assert answer.status_code == 409


def test_an_entry_whose_key_a_browser_would_resolve_away_is_refused(client: TestClient):
    answer = client.post(f"{SHOP}/entries/products", json={"code": "..", "name": "Lamp", "price": "8"})

    assert (answer.status_code, answer.json()) == (422, {"detail": "Code cannot be '.' or '..'."})


def test_a_changed_entry_is_read_by_a_program(client: TestClient):
    answer = client.put(f"{SHOP}/entries/products/P-1", json={"price": "27.50"})

    assert answer.status_code == 200
    assert client.get(PRODUCTS).json()["products"][0]["price"] == "27.50"


def test_a_deleted_entry_is_gone_for_a_program(client: TestClient):
    answer = client.delete(f"{SHOP}/entries/products/P-1")

    assert answer.status_code == 204
    assert "Kettle" not in product_names(client)


def test_an_entry_whose_key_holds_a_slash_is_changed_by_its_key(client: TestClient):
    client.post(f"{SHOP}/entries/products", json={"code": "K/1", "name": "Slashed", "price": "1"})

    answer = client.put(f"{SHOP}/entries/products/K%2F1", json={"price": "2"})

    assert (answer.status_code, answer.json()) == (200, {"code": "K/1", "name": "Slashed", "price": "2.00"})


def test_an_entry_whose_key_holds_a_slash_is_deleted_by_its_key(client: TestClient):
    client.post(f"{SHOP}/entries/products", json={"code": "K/1", "name": "Slashed", "price": "1"})

    answer = client.delete(f"{SHOP}/entries/products/K%2F1")

    assert answer.status_code == 204
    assert "Slashed" not in product_names(client)


def test_an_entry_that_is_not_there_is_not_found(client: TestClient):
    assert client.put(f"{SHOP}/entries/products/P-404", json={"price": "1"}).status_code == 404


def test_a_test_reads_what_a_program_sent(client: TestClient):
    client.put("/systems/shop/orders/P-1", json={"quantity": 12})

    assert client.get(f"{SHOP}/received/orders").json() == {"orders": [{"code": "P-1", "quantity": 12}]}


def test_a_test_reads_the_calls_a_program_made(client: TestClient):
    client.get(PRODUCTS)

    calls = client.get(f"{SHOP}/calls").json()["calls"]

    assert [(call["method"], call["path"], call["status"], call["answer"]) for call in calls] == [
        ("GET", PRODUCTS, 200, "OK")
    ]
    assert calls[0]["at"].startswith("2027-01-31T08:00:00")


def test_a_body_that_is_not_json_is_refused(client: TestClient):
    answer = client.put(f"{SHOP}/mode", content=b"mode=manual")

    assert (answer.status_code, answer.json()) == (422, {"detail": "The body is not JSON."})
