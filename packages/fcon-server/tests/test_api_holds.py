"""Holds through the API: an approver lists them, approves and rejects one with a reason (delivery-ledger, #36).

The API's requests work in the tenant `default`; each test's route has one delivery, held whole.
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_server.delivery import sending
from fcon_server.delivery.holding import ToHold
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


# What a hold would change.


@pytest.fixture
def price_held(store: Store) -> Ledger:
    """A route whose one delivery went on without order 1001, whose amount moved."""
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001, amount="200.00")))
    [change] = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    moved = kept_of(
        change,
        record={"amount": Decimal("200.00")},
        current={"amount": Decimal("100.00")},
        known_from="destination",
        rule="price-moves",
        line="amount moves over 30%",
        why="amount moves from 100.00 to 200.00, more than 30%",
    )
    route.take_out(attempt, ToHold(moved))
    route.finish_without(attempt, "1001")
    return route


def hold_of(route: Ledger) -> UUID:
    query = "SELECT id FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
    [hold] = route.run(lambda tx: tx.fetch_all(Id, query, {"route_id": route.route_id}))
    return hold.id


@dataclass(frozen=True)
class Id:
    id: UUID


def shown(api: TestClient, token: str, hold_id: UUID) -> dict[str, Any]:
    answer = api.get(f"/api/v1/holds/{hold_id}", headers=as_(token))
    assert answer.status_code == 200, answer.text
    hold: dict[str, Any] = answer.json()["hold"]
    return hold


def test_an_approver_who_may_see_personal_data_sees_what_would_change(
    api: TestClient, make_token: MakeToken, price_held: Ledger
):
    token = make_token(Role.OPERATOR, may_decide_holds=True, may_see_personal_data=True)

    hold = shown(api, token, hold_of(price_held))

    assert (hold["kind"], hold["state"], hold["version"]) == ("records", "waiting", 1)
    assert hold["changes"] == [
        {
            "key": "1001",
            "op": "upsert",
            "rule": "price-moves",
            "why": "amount moves from 100.00 to 200.00, more than 30%",
            "record": {"amount": "200.00"},
            "current": {"amount": "100.00"},
            "known_from": "destination",
        }
    ]


def test_an_approver_who_may_not_sees_the_key_and_the_rule_only(
    api: TestClient, make_token: MakeToken, price_held: Ledger
):
    hold = shown(api, make_token(Role.OPERATOR, may_decide_holds=True), hold_of(price_held))

    [change] = hold["changes"]
    assert (change["key"], change["why"], change["record"], change["current"]) == (
        "1001",
        "amount moves over 30%",
        None,
        None,
    )
    assert "200.00" not in str(hold)


def test_a_whole_deliverys_changes_are_shown_until_it_is_decided(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True, may_see_personal_data=True)
    hold_id = hold_of(held)
    before = shown(api, token, hold_id)

    api.post(f"/api/v1/holds/{hold_id}/approve", json={"reason": "fine"}, headers=as_(token))

    assert ([each["key"] for each in before["changes"]], shown(api, token, hold_id)["changes"]) == (["1001"], [])


def test_a_hold_is_shown_to_an_approver_only(api: TestClient, make_token: MakeToken, price_held: Ledger):
    token = make_token(Role.OPERATOR, may_see_personal_data=True)

    answer = api.get(f"/api/v1/holds/{hold_of(price_held)}", headers=as_(token))

    assert answer.status_code == 403


def test_another_tenants_hold_is_not_found(
    api: TestClient, make_token: MakeToken, store: Store, new_tenant: Callable[[], Context]
):
    other = new_tenant()
    dataset_id, routes = a_catalog(store, other, {"warehouse": {}})
    theirs = Ledger(store, other, dataset_id, routes["warehouse"])
    theirs.hold_whole(theirs.seal(an_order(1001)))
    token = make_token(Role.OPERATOR, may_decide_holds=True, may_see_personal_data=True)

    assert api.get(f"/api/v1/holds/{hold_of(theirs)}", headers=as_(token)).status_code == 404
