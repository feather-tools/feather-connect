"""Tests of the iFlows' allow-list (design decisions 1 and 6, A1; task 3.5).

The read iFlow passes GET of products, prices, sales orders and material documents; the write
iFlow GET of them too, PATCH of one product or price, and POST of a sales order or a material
document (decision 10); anything else, the items' own sets among it, is refused 403 in the integration layer's
plain-text answer, before the sign-in is checked. While `allow-list-refused` is on, every iFlow
call is refused that way; the sign-in still answers.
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
