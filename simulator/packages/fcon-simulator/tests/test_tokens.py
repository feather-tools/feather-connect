"""Tests of the token desk the light systems sign a program in at (light-simulator, design decision 3; task 3.1).

Two made-up systems use it as ERP 1 and POS 1 do: "client" takes client credentials, "refresh"
one refresh token. Each answers `POST /oauth/token` and one signed-in call, `GET /api/ping`.
"""

import base64
import logging
from pathlib import Path

import pytest
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator import tokens
from fcon_simulator.control import Control
from fcon_simulator.json_api import error_answer
from fcon_simulator.kit import Refusal, Setting, SimulatedSystem, SystemState
from fcon_simulator.store import Store
from fcon_simulator.tokens import ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED, add_token_route, token_desk

REFRESH_TOKEN = "made-up-refresh-token"  # noqa: S105  # a test's made-up refresh token
CLIENT = {"grant_type": "client_credentials", "client_id": "a-client", "client_secret": "a-secret"}
REFRESH = {"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN}


def desk_system(name: str, refresh_token: str | None) -> SimulatedSystem:
    """A made-up system whose only calls are the token address and one signed-in call."""

    def routes(state: SystemState) -> APIRouter:
        router = APIRouter()
        desk = token_desk(state, refresh_token)
        add_token_route(router, desk)

        @router.get("/api/ping")
        async def ping(request: Request) -> JSONResponse:
            try:
                desk.admit(request.headers.get("Authorization"))
            except Refusal as refusal:
                return error_answer(refusal)
            return JSONResponse({"pong": True})

        return router

    scenarios = (ACCESS_TOKENS_EXPIRED,) if refresh_token is None else (ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED)
    return SimulatedSystem(name=name, title=name.title(), serves=(), routes=routes, scenarios=scenarios)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client_state(clock: Clock) -> SystemState:
    return SystemState(desk_system("client", None), clock=clock)


@pytest.fixture
def refresh_state(clock: Clock) -> SystemState:
    return SystemState(desk_system("refresh", REFRESH_TOKEN), clock=clock)


@pytest.fixture
def by_client(client_state: SystemState) -> TestClient:
    return TestClient(client_state.system.app(client_state))


@pytest.fixture
def by_refresh(refresh_state: SystemState) -> TestClient:
    return TestClient(refresh_state.system.app(refresh_state))


def token_of(client: TestClient, form: dict[str, str]) -> str:
    """The access token the token address gives for `form`."""
    return client.post("/oauth/token", data=form).json()["access_token"]


def ping(client: TestClient, token: str) -> int:
    """The status of a signed-in call carrying `token`."""
    return client.get("/api/ping", headers={"Authorization": f"Bearer {token}"}).status_code


def basic(client_id: str, secret: str) -> dict[str, str]:
    """An HTTP Basic header for a client id and secret."""
    return {"Authorization": "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()}


# -- client credentials ------------------------------------------------------------------------


def test_client_details_in_the_form_get_a_bearer_token_lasting_an_hour(by_client: TestClient):
    answer = by_client.post("/oauth/token", data=CLIENT)

    assert answer.status_code == 200
    assert answer.json() == {"access_token": answer.json()["access_token"], "token_type": "Bearer", "expires_in": 3600}


def test_client_details_in_a_basic_header_get_a_token(by_client: TestClient):
    answer = by_client.post("/oauth/token", data={"grant_type": "client_credentials"}, headers=basic("any", "thing"))

    assert answer.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [{}, basic("", "secret"), basic("client", ""), {"Authorization": "Basic not base64!"}],
    ids=["none", "no id", "no secret", "not base64"],
)
def test_a_grant_without_client_details_is_an_invalid_client(by_client: TestClient, headers: dict[str, str]):
    answer = by_client.post("/oauth/token", data={"grant_type": "client_credentials"}, headers=headers)

    assert (answer.status_code, answer.json()) == (401, {"error": "invalid_client"})


@pytest.mark.parametrize("form", [{**CLIENT, "grant_type": "password"}, {}], ids=["password", "none"])
def test_a_client_desk_refuses_another_grant(by_client: TestClient, form: dict[str, str]):
    answer = by_client.post("/oauth/token", data=form)

    assert (answer.status_code, answer.json()) == (400, {"error": "unsupported_grant_type"})


def test_a_body_that_is_not_a_form_is_an_unsupported_grant(by_client: TestClient):
    answer = by_client.post("/oauth/token", json=CLIENT)

    assert (answer.status_code, answer.json()) == (400, {"error": "unsupported_grant_type"})


# -- refresh token -----------------------------------------------------------------------------


def test_the_refresh_token_gets_a_bearer_token_lasting_an_hour(by_refresh: TestClient):
    answer = by_refresh.post("/oauth/token", data={**REFRESH, "client_id": "any", "client_secret": "any"})

    assert answer.status_code == 200
    assert (answer.json()["token_type"], answer.json()["expires_in"]) == ("Bearer", 3600)


@pytest.mark.parametrize("form", [{**REFRESH, "refresh_token": "another"}, {"grant_type": "refresh_token"}])
def test_another_refresh_token_is_an_invalid_grant(by_refresh: TestClient, form: dict[str, str]):
    answer = by_refresh.post("/oauth/token", data=form)

    assert (answer.status_code, answer.json()) == (400, {"error": "invalid_grant"})


def test_a_refresh_desk_refuses_client_credentials(by_refresh: TestClient):
    answer = by_refresh.post("/oauth/token", data=CLIENT)

    assert (answer.status_code, answer.json()) == (400, {"error": "unsupported_grant_type"})


# -- the calls a token admits ------------------------------------------------------------------


def test_a_current_token_admits_a_call(by_client: TestClient):
    assert ping(by_client, token_of(by_client, CLIENT)) == 200


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer unknown"}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}],
    ids=["none", "unknown", "basic", "empty"],
)
def test_a_call_without_a_current_token_is_told_to_sign_in(by_client: TestClient, headers: dict[str, str]):
    answer = by_client.get("/api/ping", headers=headers)

    assert answer.status_code == 401
    assert "Sign in" in answer.json()["error"]


def test_the_scheme_is_read_whatever_its_case(by_client: TestClient):
    token = token_of(by_client, CLIENT)

    assert by_client.get("/api/ping", headers={"Authorization": f"bearer {token}"}).status_code == 200


def test_a_token_works_until_its_hour_is_up(by_client: TestClient, clock: Clock):
    token = token_of(by_client, CLIENT)
    clock.advance(3599)

    assert ping(by_client, token) == 200


def test_a_token_an_hour_old_is_turned_away(by_client: TestClient, clock: Clock):
    token = token_of(by_client, CLIENT)
    clock.advance(3600)

    assert ping(by_client, token) == 401


def test_each_token_is_new(by_client: TestClient):
    assert token_of(by_client, CLIENT) != token_of(by_client, CLIENT)


def test_tokens_are_not_drawn_from_the_seeded_random_numbers(by_client: TestClient, client_state: SystemState):
    before = client_state.rng.getstate()
    token_of(by_client, CLIENT)

    assert client_state.rng.getstate() == before


def test_only_the_newest_tokens_are_kept(by_client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tokens, "MAX_TOKENS", 2)
    oldest = token_of(by_client, CLIENT)
    kept = [token_of(by_client, CLIENT), token_of(by_client, CLIENT)]

    assert (ping(by_client, oldest), [ping(by_client, token) for token in kept]) == (401, [200, 200])


def test_no_token_is_logged(by_client: TestClient, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    token = token_of(by_client, CLIENT)
    ping(by_client, token)

    assert token not in caplog.text


def test_a_system_has_one_desk_whatever_the_apps_built_on_its_state(client_state: SystemState):
    first, second = TestClient(client_state.system.app(client_state)), TestClient(client_state.system.app(client_state))

    assert ping(second, token_of(first, CLIENT)) == 200


def test_a_token_still_works_after_a_reset(by_client: TestClient, client_state: SystemState):
    token = token_of(by_client, CLIENT)
    client_state.reset()

    assert ping(by_client, token) == 200


def test_a_token_still_works_after_a_restart(clock: Clock, tmp_path: Path):
    system = desk_system("client", None)
    store = Store(str(tmp_path / "state.sqlite3"))
    first = SystemState(system, clock=clock, store=store)
    token = token_of(TestClient(system.app(first)), CLIENT)
    first.reset()

    again = SystemState(system, clock=clock, store=store)

    assert ping(TestClient(system.app(again)), token) == 200
    store.close()


# -- refresh refused ---------------------------------------------------------------------------


def test_a_refused_refresh_token_is_an_invalid_grant(by_refresh: TestClient, refresh_state: SystemState):
    refresh_state.set_scenario("refresh-refused", Setting(on=True))

    answer = by_refresh.post("/oauth/token", data=REFRESH)

    assert (answer.status_code, answer.json()) == (400, {"error": "invalid_grant"})


def test_a_token_given_before_the_refresh_token_is_refused_keeps_working(
    by_refresh: TestClient, refresh_state: SystemState
):
    token = token_of(by_refresh, REFRESH)
    refresh_state.set_scenario("refresh-refused", Setting(on=True))

    assert ping(by_refresh, token) == 200


# -- tokens expired ----------------------------------------------------------------------------


def expire_now(state: SystemState, share: int = 100) -> None:
    state.set_scenario("access-tokens-expired", Setting(on=True, share=share))


def test_a_token_given_before_the_switch_is_turned_away(by_client: TestClient, client_state: SystemState):
    token = token_of(by_client, CLIENT)
    expire_now(client_state)

    assert ping(by_client, token) == 401


def test_its_share_of_calls_does_not_apply(by_client: TestClient, client_state: SystemState):
    token = token_of(by_client, CLIENT)
    expire_now(client_state, share=1)

    assert ping(by_client, token) == 401


def test_a_token_given_after_the_switch_works_while_it_stays_on(by_refresh: TestClient, refresh_state: SystemState):
    expire_now(refresh_state)
    token = token_of(by_refresh, REFRESH)
    ping(by_refresh, token)

    assert ping(by_refresh, token) == 200


def test_switching_it_on_once_more_expires_the_tokens_given_since(by_client: TestClient, client_state: SystemState):
    expire_now(client_state)
    token = token_of(by_client, CLIENT)
    expire_now(client_state)

    assert ping(by_client, token) == 401


def test_saving_every_scenario_with_it_left_on_expires_nothing(by_client: TestClient, client_state: SystemState):
    expire_now(client_state)
    token = token_of(by_client, CLIENT)

    Control({"client": client_state}).set_scenarios("client", {"access-tokens-expired": {"on": True}})

    assert ping(by_client, token) == 200
