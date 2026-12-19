"""Tests of ERP 1's addresses when it runs in the simulator app, under /systems/erp-1/ (design decision 1).

The addresses ERP 1 gives back, a posting's `Location` and every entity's `__metadata.uri`, carry
the prefix the app mounts it under, so a program that follows them reaches the entity again.
Spec: erp-simulator, "A sale posted as a sales order" and "Products read through the read iFlow".
"""

from collections.abc import Iterator

import pytest
from erp_calls import (
    MATERIAL_DOCUMENTS_PATH,
    PRICES_PATH,
    PRODUCTS_PATH,
    READ,
    SALES_ORDERS_PATH,
    WRITE,
    sign_in,
)
from fastapi.testclient import TestClient
from shop_system import Clock
from test_postings import goods_issue, order

from fcon_simulator.app import build_app
from fcon_simulator.erp import erp_system

BASE_URL = "http://127.0.0.1:8131"  # where a program reaches the simulator
SYSTEM = BASE_URL + "/systems/erp-1"  # where it reaches ERP 1


class MountedProgram:
    """A program signed in to ERP 1 in the app, with the security token it fetched."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.signed_in = sign_in(client)
        fetched = self.get(WRITE + SALES_ORDERS_PATH, {"$top": "0"}, {"X-CSRF-Token": "Fetch"})
        self.token = fetched.headers["x-csrf-token"]

    def get(self, url: str, params: dict[str, str] | None = None, headers: dict[str, str] | None = None):
        """GET `url`: a path under ERP 1, or a whole address it gave."""
        return self.client.get(url, params=params, headers={**self.signed_in, **(headers or {})})

    def post(self, path: str, body: object):
        return self.client.post(WRITE + path, json=body, headers={**self.signed_in, "X-CSRF-Token": self.token})


@pytest.fixture
def program() -> Iterator[MountedProgram]:
    """A program calling ERP 1 at its address in the app (the client's paths start under it)."""
    with TestClient(build_app([erp_system({})], clock=Clock()), base_url=SYSTEM) as client:
        yield MountedProgram(client)


@pytest.mark.parametrize(("path", "body"), [(SALES_ORDERS_PATH, order()), (MATERIAL_DOCUMENTS_PATH, goods_issue())])
def test_a_documents_location_and_addresses_lead_back_to_it_through_the_app(
    program: MountedProgram, path: str, body: dict[str, object]
):
    answer = program.post(path, body)

    assert answer.status_code == 201, answer.text
    document = answer.json()["d"]
    assert answer.headers["location"] == document["__metadata"]["uri"]
    assert answer.headers["location"].startswith(SYSTEM + WRITE + path + "(")
    assert program.get(answer.headers["location"]).status_code == 200
    navigation = next(name for name in document if name.startswith("to_"))
    for item in document[navigation]["results"]:
        assert item["__metadata"]["uri"].startswith(SYSTEM + WRITE)


@pytest.mark.parametrize("path", [PRODUCTS_PATH, PRICES_PATH, SALES_ORDERS_PATH])
def test_a_reads_addresses_lead_back_to_each_entity_through_the_app(program: MountedProgram, path: str):
    program.post(SALES_ORDERS_PATH, order())

    found = program.get(READ + path, {"$top": "1"}).json()["d"]["results"]

    assert len(found) == 1
    assert found[0]["__metadata"]["uri"].startswith(SYSTEM + READ + path + "(")
    assert program.get(found[0]["__metadata"]["uri"]).status_code == 200
