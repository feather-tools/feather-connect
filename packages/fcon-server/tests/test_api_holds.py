"""Holds through the API: an approver lists them, approves and rejects one with a reason (delivery-ledger, #36).

The API's requests work in the tenant `default`; each test's route has one delivery, held whole.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_server.app import create_app
from fcon_server.dashboard import hold_list
from fcon_server.delivery import hold_changes, sending
from fcon_server.delivery.holding import ToHold
from fcon_server.signing import SecretKeys
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-api-holds")
KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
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


def decide(api: TestClient, token: str, hold: dict[str, Any], decision: str, **body: object) -> Response:
    """The API's answer to the decision of the hold as it was read."""
    body = {"row_version": hold["row_version"], **body}
    return api.post(f"/api/v1/holds/{hold['id']}/{decision}", json=body, headers=as_(token))


def waiting_hold(api: TestClient, token: str, held: Ledger) -> dict[str, Any]:
    holds: list[dict[str, Any]] = api.get("/api/v1/holds", headers=as_(token)).json()["holds"]
    return next(each for each in holds if each["state"] == "waiting" and each["route"].endswith(".warehouse"))


@pytest.mark.parametrize(("decision", "state"), [("approve", "approved"), ("reject", "rejected")])
def test_an_approver_decides_a_hold(api: TestClient, make_token: MakeToken, held: Ledger, decision: str, state: str):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = decide(api, token, hold, decision, reason="looked")

    assert (answer.status_code, answer.json()["state"]) == (200, state)


def test_only_a_decision_that_needs_a_reason_is_refused_without_one(
    api: TestClient, make_token: MakeToken, held: Ledger
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    rejected = decide(api, token, hold, "reject")
    approved = decide(api, token, hold, "approve")

    assert (rejected.status_code, rejected.json()["error"]["code"]) == (422, "needs-a-reason")
    assert "needs a reason" in rejected.json()["error"]["message"]
    assert approved.status_code == 200, approved.text


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as client:
        yield client


def test_a_protected_environment_needs_a_reason_to_approve_anything(
    production: TestClient, make_token: MakeToken, held: Ledger, database_url: str
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(production, token, held)

    refused = decide(production, token, hold, "approve")

    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "needs-a-reason")
    with psycopg.connect(database_url) as connection:
        query = "SELECT count(*) FROM fcon.audit WHERE action = 'refused' AND table_name = 'fcon.hold' AND row_key = %s"
        assert connection.execute(query, [hold["id"]]).fetchone() == (1,)
    assert decide(production, token, hold, "approve", reason="checked").status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"row_version": "1"},
        {"row_version": 1, "rule": 7},
        {"row_version": 1, "rule": ""},
        {"row_version": 1, "keys": "1001"},
        {"row_version": 1, "keys": [1001]},
        {"row_version": 1, "group": "department=dairy"},
        {"row_version": 1, "group": 7},
        {"row_version": 1, "kinds": "deletes"},
        {"row_version": 1, "kinds": []},
        {"row_version": 1, "kinds": [["deletes"]]},
        {"row_version": 1, "kinds": ["updates"]},
    ],
    ids=[
        "no-row-version",
        "a-text-row-version",
        "a-number-rule",
        "an-empty-rule",
        "one-text",
        "number-keys",
        "a-group-by-value",
        "a-number-group",
        "one-kind",
        "no-kind",
        "a-list-of-kinds",
        "no-such-kind",
    ],
)
def test_a_decision_not_of_the_apis_form_is_refused(
    api: TestClient, make_token: MakeToken, held: Ledger, body: dict[str, object]
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = api.post(f"/api/v1/holds/{hold['id']}/approve", json=body, headers=as_(token))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


def test_a_token_without_the_right_is_refused_before_its_body(api: TestClient, make_token: MakeToken, held: Ledger):
    hold = waiting_hold(api, make_token(Role.OPERATOR, may_decide_holds=True), held)

    answer = decide(api, make_token(Role.OPERATOR), hold, "reject", reason="no")

    assert answer.status_code == 403
    assert "deciding holds needs the right to decide holds" in answer.text


def test_a_hold_decided_twice_and_one_no_one_made_are_refused(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)
    decide(api, token, hold, "approve")

    again = decide(api, token, hold, "approve")
    nobodys = decide(api, token, {**hold, "id": held.route_id}, "approve")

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
        line="amount change > 30%",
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

    assert (hold["kind"], hold["state"], hold["version"], hold["behind"]) == ("records", "waiting", 1, 0)
    assert hold["changes"] == [
        {
            "key": "1001",
            "op": "upsert",
            "rule": "price-moves",
            "why": "amount moves from 100.00 to 200.00, more than 30%",
            "record": {"amount": "200.00"},
            "current": {"amount": "100.00"},
            "current_is": "read",
            "behind": 0,
        }
    ]


def test_an_approver_who_may_not_sees_the_key_and_the_rule_only(
    api: TestClient, make_token: MakeToken, price_held: Ledger
):
    hold = shown(api, make_token(Role.OPERATOR, may_decide_holds=True), hold_of(price_held))

    [change] = hold["changes"]
    assert (change["key"], change["why"]) == ("1001", "amount change > 30%")
    assert (change["record"], change["current"], change["current_is"]) == (None, None, None)
    assert "200.00" not in str(hold)


def test_a_whole_deliverys_changes_are_shown_until_it_is_decided(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True, may_see_personal_data=True)
    hold_id = hold_of(held)
    before = shown(api, token, hold_id)

    decide(api, token, before, "approve")

    assert ([each["key"] for each in before["changes"]], shown(api, token, hold_id)["changes"]) == (["1001"], [])


def test_a_page_of_a_hold_says_where_the_next_starts(
    api: TestClient, make_token: MakeToken, price_held: Ledger, monkeypatch: pytest.MonkeyPatch
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 0)
    first = shown(api, token, hold_of(price_held))
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 1)

    answer = api.get(f"/api/v1/holds/{hold_of(price_held)}", params={"from": first["next"]}, headers=as_(token))

    assert (first["changes"], first["next"] is not None) == ([], True)
    assert ([each["key"] for each in answer.json()["hold"]["changes"]], answer.json()["hold"]["next"]) == (
        ["1001"],
        None,
    )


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

    theirs_as_read = {"id": hold_of(theirs), "row_version": 1}

    assert api.get(f"/api/v1/holds/{hold_of(theirs)}", headers=as_(token)).status_code == 404
    assert decide(api, token, theirs_as_read, "approve").status_code == 404


# Part of a hold.


def test_an_approver_decides_the_changes_of_one_rule_then_one_record(
    api: TestClient, make_token: MakeToken, price_held: Ledger
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = shown(api, token, hold_of(price_held))

    nothing = decide(api, token, hold, "approve", rule="any-delete")
    other = decide(api, token, hold, "approve", keys=["1009"])
    decided = decide(api, token, hold, "approve", rule="price-moves", keys=["1001"])

    assert [(each.status_code, each.json()["error"]["code"]) for each in (nothing, other)] == [
        (404, "nothing-waits")
    ] * 2
    assert (decided.status_code, decided.json()["state"], decided.json()["left"]) == (200, "approved", 0)


def test_part_of_a_whole_delivery_is_not_decided(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = decide(api, token, hold, "approve", keys=["1001"])

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "decided-whole")


def test_a_hold_changed_since_it_was_read_is_not_decided(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = waiting_hold(api, token, held)

    answer = decide(api, token, {**hold, "row_version": hold["row_version"] + 1}, "approve")

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "changed-by-someone-else")


# In groups, and deletes apart.


@pytest.fixture
def mixed(store: Store) -> Ledger:
    """A route grouped by department whose one hold is of order 1001, of the dairy, and the delete of 1002."""
    settings = {"approval-group": "department"}
    dataset_id, routes = a_catalog(store, DEFAULT, {"tills": {"settings": settings}})
    route = Ledger(store, DEFAULT, dataset_id, routes["tills"])
    attempt = route.started(route.seal(an_order(1001), an_order(1002)))
    dairy, gone = route.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    changes = (
        kept_of(dairy, record={"department": "dairy"}, rule="price-moves", line="amount change > 30%"),
        kept_of(gone, op="delete", record=None, current={"department": "bakery"}, known_from="last sent", rule="gone"),
    )
    route.take_out(attempt, *(ToHold(change) for change in changes))
    return route


def test_a_hold_is_shown_in_groups_and_decided_by_one(api: TestClient, make_token: MakeToken, mixed: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True, may_see_personal_data=True)
    path = f"/api/v1/holds/{hold_of(mixed)}"

    hold = api.get(path, params={"by": "field"}, headers=as_(token)).json()["hold"]
    dairy, bakery = sorted(hold["groups"], key=lambda group: group["says"], reverse=True)
    decided = decide(api, token, hold, "approve", group=dairy["group"]).json()

    assert (dairy["says"], dairy["changes"], dairy["deletes"], dairy["rule"]) == ("dairy", 1, 0, None)
    assert (bakery["says"], bakery["deletes"]) == ("bakery", 1)
    assert (decided["state"], decided["left"]) == ("waiting", 1)
    assert api.get(path, params={"by": "price"}, headers=as_(token)).status_code == 422
    assert shown(api, token, hold_of(mixed))["groups"] is None


def test_deletes_are_approved_with_changes_only_when_both_are_named(
    api: TestClient, make_token: MakeToken, mixed: Ledger
):
    token = make_token(Role.OPERATOR, may_decide_holds=True)
    hold = shown(api, token, hold_of(mixed))

    refused = decide(api, token, hold, "approve", reason="sold out")
    changes = decide(api, token, hold, "approve", kinds=["changes"])

    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "mixed-approval")
    assert "1 change and 1 delete" in refused.text
    assert (changes.status_code, changes.json()["left"]) == (200, 1)


def test_the_holds_are_listed_a_page_at_a_time(
    api: TestClient, make_token: MakeToken, store: Store, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(hold_list, "PAGE", 1)  # a page of one hold, so two holds make two pages at least
    dataset_id, routes = a_catalog(store, DEFAULT, {"warehouse": {}, "crm": {}})
    for name in ("warehouse", "crm"):
        route = Ledger(store, DEFAULT, dataset_id, routes[name])
        route.hold_whole(route.seal(an_order(1001)))
    token = make_token(Role.OPERATOR, may_decide_holds=True)

    first = api.get("/api/v1/holds", headers=as_(token)).json()
    second = api.get("/api/v1/holds", params={"from": first["next"]}, headers=as_(token)).json()

    assert (len(first["holds"]), len(second["holds"])) == (1, 1)
    assert first["holds"][0]["id"] != second["holds"][0]["id"]


def test_a_place_that_is_no_key_starts_the_list(api: TestClient, make_token: MakeToken, held: Ledger):
    token = make_token(Role.OPERATOR, may_decide_holds=True)

    from_start = api.get("/api/v1/holds", headers=as_(token)).json()
    made_up = api.get("/api/v1/holds", params={"from": "made-up"}, headers=as_(token)).json()

    assert made_up == from_start
