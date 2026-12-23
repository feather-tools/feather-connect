"""Budgets through the API: anyone may list them; an operator sets and clears their limits (call-budgets, decision 2).

The API's requests work in the tenant `default`, which every API test shares, so each test names
a budget of its own.
"""

import secrets
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fcon_server.app import create_app
from fcon_server.signing import SecretKeys
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
type MakeToken = Callable[..., str]


@pytest.fixture
def budget() -> str:
    """A budget's name of the test's own."""
    return f"shop-{secrets.token_hex(4)}"


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    with TestClient(
        create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    ) as client:
        yield client


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def listed(api: TestClient, token: str, budget: str) -> dict[str, Any]:
    budgets: list[dict[str, Any]] = api.get("/api/v1/budgets", headers=as_(token)).json()["budgets"]
    return next(each for each in budgets if each["name"] == budget)


def test_an_operator_sets_a_limit(api: TestClient, make_token: MakeToken, budget: str):
    token = make_token(Role.OPERATOR)

    answer = api.post(
        f"/api/v1/budgets/{budget}", json={"per_day": 100, "reason": "the shop's limit"}, headers=as_(token)
    )

    assert (answer.status_code, answer.json()["per_day"], answer.json()["reserved_percent"]) == (200, 100, 0)


def test_a_viewer_lists_the_limits_and_the_calls_used(api: TestClient, make_token: MakeToken, budget: str):
    api.post(
        f"/api/v1/budgets/{budget}", json={"per_second": 5, "per_day": 100}, headers=as_(make_token(Role.OPERATOR))
    )

    shown = listed(api, make_token(Role.VIEWER), budget)

    assert shown == {
        "name": budget,
        "per_second": 5,
        "per_minute": None,
        "per_hour": None,
        "per_day": 100,
        "reserved_percent": 0,
        "is_named_in_code": False,
        "windows": shown["windows"],
    }
    assert [(window["length"], window["used"]) for window in shown["windows"]] == [("second", 0), ("day", 0)]


def test_an_operator_clears_the_limits(api: TestClient, make_token: MakeToken, budget: str):
    token = make_token(Role.OPERATOR)
    api.post(f"/api/v1/budgets/{budget}", json={"per_day": 100}, headers=as_(token))

    answer = api.post(f"/api/v1/budgets/{budget}/clear", json={"reason": "lifted"}, headers=as_(token))

    assert (answer.status_code, answer.json()["per_day"]) == (200, None)


@pytest.mark.parametrize("path", ["", "/clear"], ids=["set", "clear"])
def test_a_viewer_may_not_change_a_budget(api: TestClient, make_token: MakeToken, budget: str, path: str):
    answer = api.post(f"/api/v1/budgets/{budget}{path}", json={"per_day": 100}, headers=as_(make_token(Role.VIEWER)))

    assert (answer.status_code, answer.json()["error"]["message"]) == (
        403,
        "only an operator or above may change budgets",
    )


def test_a_wrong_limit_is_refused_saying_why(api: TestClient, make_token: MakeToken, budget: str):
    answer = api.post(f"/api/v1/budgets/{budget}", json={"per_day": 0}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"], answer.json()["error"]["message"]) == (
        422,
        "limits-refused",
        "a limit is a whole number of calls from 1 up: per_day 0",
    )


@pytest.mark.parametrize(
    "body",
    [{"per_day": "100"}, {"per_hour": 1.5}, {"reserved_percent": True}],
    ids=["text", "fraction", "true"],
)
def test_a_limit_that_is_not_a_whole_number_is_refused(
    api: TestClient, make_token: MakeToken, budget: str, body: dict[str, object]
):
    answer = api.post(f"/api/v1/budgets/{budget}", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


def test_a_protected_environment_refuses_a_change_without_a_reason(
    production: TestClient, make_token: MakeToken, budget: str
):
    answer = production.post(f"/api/v1/budgets/{budget}", json={"per_day": 100}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "needs-a-reason")


def test_a_protected_environment_takes_a_change_with_a_reason(
    production: TestClient, make_token: MakeToken, budget: str
):
    answer = production.post(
        f"/api/v1/budgets/{budget}/clear", json={"reason": "lifted"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert answer.status_code == 200
