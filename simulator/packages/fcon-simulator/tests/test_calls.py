"""Tests of the call desk and a system served alone (fcon_simulator.calls, fcon_simulator.system).

Each common call fault's answer, the share drawn from the seed, a system's own scenario and its own
answer to a common one, and the call log (design decisions 2 and 5; tasks 3.2, 3.5).
"""

import logging
from dataclasses import replace

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from fcon_simulator import state as state_module
from fcon_simulator.calls import answer_text
from fcon_simulator.kit import Scenario, SimulatedSystem, SystemState, json_answer
from fcon_simulator.state import Setting


def client_of(state: SystemState) -> TestClient:
    return TestClient(state.system.app(state))


def on(state: SystemState, scenario: str, share: int = 100) -> None:
    state.set_scenario(scenario, Setting(on=True, share=share))


def test_a_system_served_alone_answers_at_its_own_routes(shop: SimulatedSystem):
    with TestClient(shop.app()) as client:
        answer = client.get("/products")

    assert [product["code"] for product in answer.json()["products"]] == ["P-1", "P-2"]


def test_a_malformed_body_is_refused_with_what_is_wrong(state: SystemState):
    answer = client_of(state).put("/orders/O-1", content=b"{not json")

    assert (answer.status_code, answer.json()) == (422, {"detail": "The body is not JSON."})


def test_a_body_that_is_not_an_object_is_refused(state: SystemState):
    answer = client_of(state).put("/orders/O-1", json=[3])

    assert (answer.status_code, answer.json()) == (422, {"detail": "The body must be a JSON object."})


@pytest.mark.parametrize(
    ("scenario", "status", "says"),
    [
        ("refused-call", 403, "The call was refused."),
        ("failed-call", 500, "The system failed to answer the call."),
        ("call-limit-reached", 429, "Too many calls: try again in 60 seconds."),
        ("sign-in-expired", 401, "The sign-in has expired."),
        ("sign-in-refused", 401, "The sign-in was refused."),
    ],
)
def test_a_call_fault_answers_in_place_of_the_system(state: SystemState, scenario: str, status: int, says: str):
    on(state, scenario)

    answer = client_of(state).get("/products")

    assert (answer.status_code, answer.json()) == (status, {"detail": says})


def test_a_call_limit_says_when_to_try_again(state: SystemState):
    on(state, "call-limit-reached")

    assert client_of(state).get("/products").headers["retry-after"] == "60"


def test_a_call_fault_on_for_a_share_answers_some_calls_but_not_all(state: SystemState):
    on(state, "failed-call", share=50)
    client = client_of(state)

    statuses = {client.get("/products").status_code for _ in range(40)}

    assert statuses == {200, 500}


def test_a_slow_call_is_answered_after_the_wait(state: SystemState):
    state.slow_seconds = 0.05
    on(state, "slow-call")

    answer = client_of(state).get("/products")

    assert answer.status_code == 200
    assert state.calls()[0].milliseconds >= 50
    assert state.calls()[0].answer == "Slow call"


def test_a_dropped_call_sends_less_than_it_promised(state: SystemState):
    on(state, "dropped-call")

    answer = client_of(state).get("/products")

    assert len(answer.content) < int(answer.headers["content-length"])
    assert state.calls()[0].answer == "Dropped call"


def test_each_call_is_logged_with_its_answer(state: SystemState):
    on(state, "refused-call")

    client_of(state).get("/products")

    call = state.calls()[0]
    assert (call.method, call.path, call.status, call.answer) == ("GET", "/products", 403, "Refused call")


def test_a_call_answered_by_the_system_is_logged_as_ok(state: SystemState):
    client_of(state).put("/orders/O-1", json={"quantity": 2})

    assert (state.calls()[0].status, state.calls()[0].answer) == (200, "OK")


def test_each_call_writes_one_log_line(state: SystemState, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon_simulator.calls"):
        client_of(state).get("/products")

    assert caplog.messages[-1].startswith("simulator shop GET /products 200 ")


def broken_routes(_state: SystemState) -> APIRouter:
    """A system's API whose one route fails: a mistake in a plug-in."""
    router = APIRouter()

    @router.get("/broken")
    async def broken() -> None:
        raise RuntimeError("a mistake in the plug-in")

    return router


def test_a_call_whose_route_fails_is_logged_as_a_server_error(shop: SimulatedSystem, caplog: pytest.LogCaptureFixture):
    state = SystemState(replace(shop, routes=broken_routes))

    with caplog.at_level(logging.INFO, logger="fcon_simulator.calls"):
        answer = TestClient(state.system.app(state), raise_server_exceptions=False).get("/broken")

    assert answer.status_code == 500
    assert (state.calls()[0].status, state.calls()[0].answer) == (500, "Internal Server Error")
    assert caplog.messages[-1].startswith("simulator shop GET /broken 500 ")


def test_the_call_log_keeps_the_last_calls_newest_first(state: SystemState, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(state_module, "MAX_CALLS", 3)
    state.reset()  # the log is made anew with the smaller limit
    client = client_of(state)
    for code in ("A", "B", "C", "D"):
        client.put(f"/orders/{code}", json={"quantity": 1})

    assert [call.path for call in state.calls()] == ["/orders/D", "/orders/C", "/orders/B"]


@pytest.mark.parametrize(
    ("status", "text"), [(200, "OK"), (201, "OK"), (404, "Not Found"), (422, "Unprocessable Content")]
)
def test_an_answer_without_a_scenario_is_named_by_its_status(status: int, text: str):
    assert answer_text(status) == text


def test_a_system_own_scenario_answers_its_own_way(shop: SimulatedSystem):
    stale = Scenario("stale-version", "Stale version", json_answer(412, "The version is stale."))
    state = SystemState(replace(shop, scenarios=(stale,)))
    on(state, "stale-version")

    answer = client_of(state).get("/products")

    assert (answer.status_code, state.calls()[0].answer) == (412, "Stale version")


def test_a_system_answers_a_common_scenario_in_its_own_format(shop: SimulatedSystem):
    own = json_answer(429, "Rate limit exceeded (own format).")
    state = SystemState(replace(shop, answers={"call-limit-reached": own}))
    on(state, "call-limit-reached")

    assert client_of(state).get("/products").json() == {"detail": "Rate limit exceeded (own format)."}


def test_a_system_name_that_cannot_be_an_address_segment_is_a_mistake(shop: SimulatedSystem):
    with pytest.raises(ValueError, match="lower-case letters, digits and dashes"):
        replace(shop, name="My Shop")


@pytest.mark.parametrize(
    ("serves", "receives", "clashing"),
    [(("products", "products"), (), "products"), (("products",), ("products",), "products"), (("flaky",), (), "flaky")],
    ids=["served-twice", "served-and-received", "a-tab-of-the-page"],
)
def test_kinds_the_page_cannot_tell_apart_are_a_mistake(
    shop: SimulatedSystem, serves: tuple[str, ...], receives: tuple[str, ...], clashing: str
):
    kind = shop.serves[0]

    with pytest.raises(ValueError, match=f"Shop's kinds of entry need names of their own.*: {clashing} clashes"):
        replace(
            shop,
            serves=tuple(replace(kind, name=name) for name in serves),
            receives=tuple(replace(kind, name=name) for name in receives),
        )
