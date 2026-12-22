"""Tests of the iFlows' allow-list (design decisions 1 and 6, A1; task 3.5).

The read iFlow passes GET of products, prices, sales orders and material documents; the write
iFlow GET of them too, PATCH of one product or price, and POST of a sales order or a material
document (decision 10); anything else, the items' own sets among it, is refused 403 in the integration layer's
plain-text answer, before the sign-in is checked. While `allow-list-refused` is on, every iFlow
call is refused that way; the sign-in still answers. What each iFlow's `_info` says it lets
through is exactly what it lets through.
"""

import pytest
from erp_calls import (
    MATERIAL_DOCUMENTS_PATH,
    PRICES_PATH,
    PRODUCTS,
    PRODUCTS_PATH,
    READ,
    SALES_ORDERS_PATH,
    SERVICES,
    TOKEN,
    WRITE,
    one,
    sign_in,
)
from fastapi.testclient import TestClient

from fcon_simulator.erp.iflows import ANY_METHOD, allowed_call
from fcon_simulator.erp.metadata import METADATA_SERVICES, metadata_path
from fcon_simulator.erp.odata import ENTITY_SETS
from fcon_simulator.kit import Setting, SystemState

SALES_ORDER_ITEMS = READ + SERVICES + "API_SALES_ORDER_SRV/A_SalesOrderItem"


def assert_refused_by_cpi(answer_status: int, content_type: str, text: str) -> None:
    assert answer_status == 403
    assert content_type.startswith("text/plain")
    assert text == "Forbidden: the integration flow does not allow this call."


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", SALES_ORDER_ITEMS),
        ("GET", READ + SERVICES + "API_PRODUCT_SRV/A_ProductPlant"),
        ("GET", READ + "sap/opu/odata/sap/API_SALES_ORDER_SRV/$metadata"),
        ("PATCH", WRITE + "sap/opu/odata/sap/API_PRODUCT_SRV/$metadata"),
        ("PATCH", one(READ + PRICES_PATH, "0000001001")),
        ("POST", WRITE + PRICES_PATH),
        ("DELETE", one(WRITE + PRICES_PATH, "0000001001")),
        ("PATCH", WRITE + PRICES_PATH),
        ("GET", "/http/fcon/other/" + PRICES_PATH),
        ("POST", WRITE + PRODUCTS_PATH),
        ("POST", READ + SALES_ORDERS_PATH),
        ("POST", one(WRITE + SALES_ORDERS_PATH, "1000000001")),
        ("PATCH", one(WRITE + SALES_ORDERS_PATH, "1000000001")),
        ("DELETE", one(WRITE + SALES_ORDERS_PATH, "1000000001")),
        ("GET", READ + SERVICES + "API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentItem"),
        ("PATCH", WRITE + MATERIAL_DOCUMENTS_PATH + "(MaterialDocumentYear='2027',MaterialDocument='4900000001')"),
    ],
    ids=["sales-order-items", "another-entity-set", "another-services-metadata", "patch-metadata", "read-iflow-patch", "post-a-price", "delete",
         "patch-a-list", "another-iflow", "post-a-product", "read-iflow-post", "post-one-sales-order",
         "patch-a-sales-order", "delete-a-sales-order", "material-document-items", "patch-a-material-document"],
)  # fmt: skip
def test_a_call_off_the_allow_list_is_refused_before_the_sign_in(client: TestClient, method: str, path: str):
    answer = client.request(method, path, params={"$format": "json"})

    assert_refused_by_cpi(answer.status_code, answer.headers["content-type"], answer.text)


def test_a_call_off_the_allow_list_is_refused_when_signed_in_too(client: TestClient):
    answer = client.get(SALES_ORDER_ITEMS, headers=sign_in(client))

    assert_refused_by_cpi(answer.status_code, answer.headers["content-type"], answer.text)


def test_the_allow_list_refusing_every_call_refuses_the_products(client: TestClient, state: SystemState):
    signed_in = sign_in(client)
    state.set_scenario("allow-list-refused", Setting(on=True))

    answer = client.get(PRODUCTS, headers=signed_in)

    assert_refused_by_cpi(answer.status_code, answer.headers["content-type"], answer.text)


def test_the_sign_in_answers_while_the_allow_list_refuses_every_call(client: TestClient, state: SystemState):
    state.set_scenario("allow-list-refused", Setting(on=True))

    assert client.post(TOKEN, data={"grant_type": "client_credentials"}, auth=("a", "b")).status_code == 200


# -- what each iFlow says it lets through is what it lets through --------------------------

ITEM_SETS = [f"{SERVICES}{each.service}/{each.items.name}" for each in ENTITY_SETS.values() if each.items is not None]
CANDIDATE_PATHS = (  # every path an iFlow might be asked for: each entity and item set, each service's $metadata
    *(entity_set.path for entity_set in ENTITY_SETS.values()),
    *ITEM_SETS,
    *(metadata_path(service) for service in (*METADATA_SERVICES, "API_SALES_ORDER_SRV")),
)


def advertised(client: TestClient, iflow: str) -> list[str]:
    """The allow-list the iFlow's `_info` says it has."""
    return client.get(f"/http/fcon/{iflow}/_info", headers=sign_in(client)).json()["allow_list"]


@pytest.mark.parametrize("iflow", ["read", "write"])
def test_every_call_an_iflow_passes_is_on_the_list_it_advertises(client: TestClient, iflow: str):
    passed = {
        f"{method} {path}"
        for method in ANY_METHOD
        for path in CANDIDATE_PATHS
        for asked in (path, f"{path}('X')")
        if allowed_call(iflow, method, asked) is not None
    }

    assert passed == set(advertised(client, iflow))


@pytest.mark.parametrize("iflow", ["read", "write"])
def test_every_call_an_iflow_advertises_reaches_the_erp(client: TestClient, iflow: str):
    signed_in = sign_in(client)
    for call in advertised(client, iflow):
        method, path = call.split(" ", 1)
        asked = f"/http/fcon/{iflow}/{path}" + ("('X')" if method == "PATCH" else "")

        answer = client.request(method, asked, headers=signed_in, json={})

        assert answer.headers["x-fcon-source"] == "sap", call
