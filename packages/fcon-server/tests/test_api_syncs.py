"""Syncs by id through the API: an operator starts one, once for its id; refusals in the API's form (issue 208).

The API's requests work in the tenant `default`, which every API test shares, so each test makes
a dataset of its own there.
"""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from server_kit import PushedCatalog, a_pushed_catalog

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

type MakeToken = Callable[..., str]

REASON = "the warehouse lost it"


def in_default(store: Store, event_kind: str = "trigger") -> PushedCatalog:
    context = Context(request_tenant(), "system:test", "test-syncs")
    return a_pushed_catalog(store, context, event_kind=event_kind, routes=("warehouse", "crm"))


@pytest.fixture
def shop(store: Store) -> PushedCatalog:
    """A dataset of trigger events, fetched by key, sent to warehouse and crm, in the API's tenant."""
    return in_default(store)


@pytest.fixture
def operator(make_token: MakeToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_token(Role.OPERATOR)}"}


def syncs_of(catalog: PushedCatalog) -> str:
    return f"/api/v1/datasets/{catalog.dataset}/syncs"


def ticked(database_url: str, sync_id: str) -> list[UUID]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute("SELECT route_id FROM fcon.sync_route WHERE sync_request_id = %s", (sync_id,))
        return [row[0] for row in rows]


def error_of(answer: Any) -> tuple[int, str]:
    return answer.status_code, answer.json()["error"]["code"]


def test_an_operator_starts_a_sync(api: TestClient, shop: PushedCatalog, operator: dict[str, str]):
    answer = api.post(syncs_of(shop), json={"ids": ["1001"], "force": False}, headers=operator)

    body = answer.json()
    assert answer.status_code == 201
    assert body == {"id": body["id"], "url": f"/data/{shop.dataset}/syncs/{body['id']}"}


def test_the_same_id_sent_again_is_answered_200_with_the_same_body(
    api: TestClient, shop: PushedCatalog, operator: dict[str, str]
):
    asked = {"ids": ["1001"], "id": str(uuid4())}
    first = api.post(syncs_of(shop), json=asked, headers=operator)

    again = api.post(syncs_of(shop), json=asked, headers=operator)

    assert (again.status_code, again.json()) == (200, first.json())


@pytest.mark.parametrize("name", ["warehouse", "full"], ids=["local-name", "full-name"])
def test_a_force_push_goes_to_the_route_named(
    api: TestClient, shop: PushedCatalog, operator: dict[str, str], database_url: str, name: str
):
    named = shop.dataset.split(".")[0] + ".warehouse" if name == "full" else name

    answer = api.post(
        syncs_of(shop), json={"ids": ["1001"], "force": True, "routes": [named], "reason": REASON}, headers=operator
    )

    assert ticked(database_url, answer.json()["id"]) == [shop.routes["warehouse"]]


def test_a_viewer_is_refused(api: TestClient, shop: PushedCatalog, make_token: MakeToken):
    viewer = {"Authorization": f"Bearer {make_token(Role.VIEWER)}"}

    assert error_of(api.post(syncs_of(shop), json={"ids": ["1001"]}, headers=viewer)) == (403, "not-allowed")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"ids": [str(n) for n in range(101)]}, "bad-request"),
        ({"ids": []}, "bad-request"),
        ({"ids": "1001"}, "bad-request"),
        ({"ids": [1001]}, "bad-request"),
        ({"ids": ["1001"], "force": "yes"}, "bad-request"),
        ({"ids": ["1001"], "routes": "warehouse"}, "bad-request"),
        ({"ids": ["1001"], "force": True, "routes": ["elsewhere"], "reason": REASON}, "bad-request"),
        ({"ids": ["1001"], "id": "not-an-id"}, "bad-request"),
        ({"ids": ["1001"], "force": True}, "needs-a-reason"),
    ],
    ids=[
        "101-ids",
        "no-id",
        "ids-not-a-list",
        "id-not-text",
        "force-not-a-flag",
        "routes-not-a-list",
        "not-its-route",
        "sync-id-not-a-uuid",
        "force-without-reason",
    ],
)
def test_a_sync_breaking_a_rule_is_refused_422(
    api: TestClient, shop: PushedCatalog, operator: dict[str, str], body: dict[str, object], code: str
):
    assert error_of(api.post(syncs_of(shop), json=body, headers=operator)) == (422, code)


def test_a_dataset_that_can_not_fetch_by_key_is_refused_saying_why(
    api: TestClient, store: Store, operator: dict[str, str]
):
    full = in_default(store, event_kind="full")

    answer = api.post(syncs_of(full), json={"ids": ["1001"]}, headers=operator)

    message = answer.json()["error"]["message"]
    assert (answer.status_code, "events" in message, "fetch" in message) == (422, True, True)


def test_a_dataset_the_tenant_has_not_is_not_found(api: TestClient, operator: dict[str, str]):
    answer = api.post("/api/v1/datasets/shop.nothing/syncs", json={"ids": ["1001"]}, headers=operator)

    assert error_of(answer) == (404, "not-found")


def test_a_sync_id_of_another_dataset_is_refused_409(
    api: TestClient, store: Store, shop: PushedCatalog, operator: dict[str, str]
):
    sync_id = str(uuid4())
    api.post(syncs_of(in_default(store)), json={"ids": ["1001"], "id": sync_id}, headers=operator)

    answer = api.post(syncs_of(shop), json={"ids": ["1001"], "id": sync_id}, headers=operator)

    assert answer.status_code == 409
