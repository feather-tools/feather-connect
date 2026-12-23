"""Holds through the API: an approver lists them, approves and rejects one with a reason (delivery-ledger, #36).

The API's requests work in the tenant `default`; each test's route has one delivery, held whole.
"""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from server_kit import Ledger, a_catalog, an_order

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-api-holds")
type MakeToken = Callable[..., str]


@pytest.fixture
def held(store: Store) -> Ledger:
    """A route whose one delivery is held whole."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"warehouse": {}})
    route = Ledger(store, DEFAULT, dataset_id, routes["warehouse"])
    route.hold_whole(route.seal(an_order(1001)))
    return route


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def waiting_hold(api: TestClient, token: str, held: Ledger) -> dict[str, Any]:
    holds: list[dict[str, Any]] = api.get("/api/v1/holds", headers=as_(token)).json()["holds"]
    return next(each for each in holds if each["state"] == "waiting" and each["route"].endswith(".warehouse"))


@pytest.mark.parametrize(("decision", "state"), [("approve", "approved"), ("reject", "rejected")])
def test_an_approver_decides_a_hold(api: TestClient, make_token: MakeToken, held: Ledger, decision: str, state: str):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = api.post(f"/api/v1/holds/{hold['id']}/{decision}", json={"reason": "looked"}, headers=as_(token))

    assert (answer.status_code, answer.json()["state"]) == (200, state)


def test_a_decision_needs_a_reason(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = api.post(f"/api/v1/holds/{hold['id']}/approve", json={}, headers=as_(token))

    assert answer.status_code == 422


def test_a_token_without_the_right_is_refused_before_its_body(api: TestClient, make_token: MakeToken, held: Ledger):
    hold = waiting_hold(api, make_token(Role.OPERATOR, may_decide_holds=True), held)

    answer = api.post(
        f"/api/v1/holds/{hold['id']}/reject", json={"reason": "no"}, headers=as_(make_token(Role.OPERATOR))
    )

    assert answer.status_code == 403
    assert "deciding holds needs the right to decide holds" in answer.text


def test_a_hold_decided_twice_and_one_no_one_made_are_refused(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)
    api.post(f"/api/v1/holds/{hold['id']}/approve", json={"reason": "fine"}, headers=as_(token))

    again = api.post(f"/api/v1/holds/{hold['id']}/approve", json={"reason": "fine"}, headers=as_(token))
    nobodys = api.post(f"/api/v1/holds/{held.route_id}/approve", json={"reason": "fine"}, headers=as_(token))

    assert (again.status_code, nobodys.status_code) == (409, 404)
