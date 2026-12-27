"""Tests of what the integration layer says of itself and of each answer (issue 124, design decision 10; task 3.2).

Each iFlow answers `_info` (its version and its allow-list) to a program signed in; each answer
carries `X-Fcon-Source`: `cpi` when the integration layer gave it, `sap` when the ERP did. The
ERP's `$metadata` of the products and prices services passes the iFlows. Two failure scenarios:
the old iFlow (`_info` says 0.9.0) and the ERP refusing the products. Spec: erp-simulator, "Each
iFlow says its version and what it lets through" and "Each answer says who gave it".
"""

import pytest
from erp_calls import PRICES, PRODUCTS, READ, SERVICES, TOKEN, WRITE, one, sign_in
from fastapi.testclient import TestClient

from fcon_simulator.kit import Setting, SystemState

SOURCE = "x-fcon-source"
PRODUCT_METADATA = READ + SERVICES + "API_PRODUCT_SRV/$metadata"
PRICE_METADATA = READ + SERVICES + "API_SLSPRICINGCONDITIONRECORD_SRV/$metadata"


@pytest.fixture
def signed_in(client: TestClient) -> dict[str, str]:
    return sign_in(client)


def test_the_read_iflow_says_it_is_version_1_1_0_and_the_reads_it_lets_through(
    client: TestClient, signed_in: dict[str, str]
):
    answer = client.get(READ + "_info", headers=signed_in)

    assert (answer.status_code, answer.json()) == (
        200,
        {
            "version": "1.1.0",
            "entry_point": "read",
            "allow_list": [
                "GET sap/opu/odata/sap/API_PRODUCT_SRV/A_Product",
                "GET sap/opu/odata/sap/API_PRODUCT_SRV/$metadata",
                "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity",
                "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord",
                "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/$metadata",
                "GET sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
                "GET sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
            ],
        },
    )


def test_the_write_iflow_names_its_reads_changes_and_posts(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(WRITE + "_info", headers=signed_in)

    assert (answer.json()["entry_point"], answer.json()["allow_list"]) == (
        "write",
        [
            "GET sap/opu/odata/sap/API_PRODUCT_SRV/A_Product",
            "GET sap/opu/odata/sap/API_PRODUCT_SRV/$metadata",
            "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity",
            "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord",
            "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/$metadata",
            "GET sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
            "GET sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
            "PATCH sap/opu/odata/sap/API_PRODUCT_SRV/A_Product",
            "PATCH sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity",
            "POST sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
            "POST sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
        ],
    )


def test_the_iflows_own_description_is_marked_as_the_integration_layers(client: TestClient, signed_in: dict[str, str]):
    assert client.get(READ + "_info", headers=signed_in).headers[SOURCE] == "cpi"


def test_the_old_iflow_says_it_is_version_0_9_0(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.set_scenario("old-iflow", Setting(on=True))

    assert client.get(READ + "_info", headers=signed_in).json()["version"] == "0.9.0"


def test_the_iflows_description_needs_a_sign_in(client: TestClient):
    answer = client.get(READ + "_info")

    assert (answer.status_code, answer.headers[SOURCE]) == (401, "cpi")


@pytest.mark.parametrize("path", ["/http/fcon/other/_info", READ + "_info/more"], ids=["another-iflow", "below-it"])
def test_no_description_is_given_but_the_iflows_own(client: TestClient, signed_in: dict[str, str], path: str):
    answer = client.get(path, headers=signed_in)

    assert (answer.status_code, answer.headers[SOURCE]) == (403, "cpi")


def test_the_iflows_description_is_refused_while_the_allow_list_refuses_every_call(
    client: TestClient, signed_in: dict[str, str], state: SystemState
):
    state.set_scenario("allow-list-refused", Setting(on=True))

    assert client.get(READ + "_info", headers=signed_in).status_code == 403


def test_the_iflows_description_is_only_read(client: TestClient, signed_in: dict[str, str]):
    assert client.post(WRITE + "_info", headers=signed_in).status_code == 403


@pytest.mark.parametrize(
    ("path", "entity_set"),
    [(PRODUCT_METADATA, "A_Product"), (PRICE_METADATA, "A_SlsPrcgCndnRecdValidity")],
    ids=["products", "prices"],
)
def test_a_services_metadata_names_its_entity_sets(
    client: TestClient, signed_in: dict[str, str], path: str, entity_set: str
):
    answer = client.get(path, headers=signed_in)

    assert (answer.status_code, answer.headers["content-type"]) == (200, "application/xml")
    assert answer.text.startswith('<?xml version="1.0" encoding="utf-8"?>')
    assert f'<EntitySet Name="{entity_set}"' in answer.text
    assert answer.headers[SOURCE] == "sap"


# What the SAP connector reads of each service, as its self-check looks for it in the $metadata.
PRODUCT_NAMES = (
    "A_Product", "Product", "ProductType", "BaseUnit", "ProductGroup", "LastChangeDateTime",
    "to_Description", "Language", "ProductDescription",
    "to_SalesDelivery", "ProductSalesOrg", "ProductDistributionChnl", "ProductSalesStatus", "IsMarkedForDeletion",
    "to_ProductSalesTax", "Country", "TaxCategory", "TaxClassification",
    "to_ProductUnitsOfMeasure", "to_InternationalArticleNumber", "ProductStandardID", "IsMainGlobalTradeItemNumber",
)  # fmt: skip
PRICE_NAMES = (
    "A_SlsPrcgConditionRecord", "ConditionRecord", "ConditionType", "ConditionRateValue", "ConditionCurrency",
    "ConditionQuantity", "ConditionQuantityUnit", "ConditionIsDeleted", "CreationDate", "NumberOfDaysSinceLastChange",
    "to_SlsPrcgCndnRecdValidity", "A_SlsPrcgCndnRecdValidity", "Material", "SalesOrganization", "DistributionChannel",
    "ConditionValidityStartDate", "ConditionValidityEndDate", "to_SlsPrcgConditionRecord",
)  # fmt: skip


@pytest.mark.parametrize(
    ("path", "names"), [(PRODUCT_METADATA, PRODUCT_NAMES), (PRICE_METADATA, PRICE_NAMES)], ids=["products", "prices"]
)
def test_a_services_metadata_names_everything_the_connector_reads(
    client: TestClient, signed_in: dict[str, str], path: str, names: tuple[str, ...]
):
    text = client.get(path, headers=signed_in).text

    assert [name for name in names if f'Name="{name}"' not in text] == []


def test_a_services_metadata_needs_a_sign_in(client: TestClient):
    assert client.get(PRODUCT_METADATA).status_code == 401


def test_a_services_metadata_answers_the_security_token_when_asked(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(WRITE + SERVICES + "API_PRODUCT_SRV/$metadata", headers={**signed_in, "X-CSRF-Token": "Fetch"})

    assert answer.headers["x-csrf-token"]


def test_an_erp_answer_is_marked_as_the_erps(client: TestClient, signed_in: dict[str, str]):
    assert client.get(PRODUCTS, headers=signed_in).headers[SOURCE] == "sap"


def test_an_erp_refusal_is_marked_as_the_erps(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(PRICES, "0000009999"), headers=signed_in)

    assert (answer.status_code, answer.headers[SOURCE]) == (404, "sap")


def test_an_allow_list_refusal_is_marked_as_the_integration_layers(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(READ + SERVICES + "API_PRODUCT_SRV/A_ProductPlant", headers=signed_in)

    assert (answer.status_code, answer.headers[SOURCE]) == (403, "cpi")


def test_a_call_not_signed_in_is_refused_by_the_integration_layer(client: TestClient):
    assert client.get(PRODUCTS).headers[SOURCE] == "cpi"


def test_the_sign_in_is_the_integration_layers(client: TestClient):
    answer = client.post(TOKEN, data={"grant_type": "client_credentials"}, auth=("a", "b"))

    assert answer.headers[SOURCE] == "cpi"


def test_a_common_scenario_is_answered_as_the_erps(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.set_scenario("failed-call", Setting(on=True))

    assert client.get(PRODUCTS, headers=signed_in).headers[SOURCE] == "sap"


@pytest.mark.parametrize("path", [PRODUCTS, one(PRODUCTS, "FG-1001")], ids=["the-list", "one"])
def test_the_erp_refusing_the_products_refuses_each_read_of_them(
    client: TestClient, signed_in: dict[str, str], state: SystemState, path: str
):
    state.set_scenario("erp-refuses-products", Setting(on=True))

    answer = client.get(path, headers=signed_in)

    assert (answer.status_code, answer.json()["error"]["message"]["value"], answer.headers[SOURCE]) == (
        403,
        "No authorization for API_PRODUCT_SRV",
        "sap",
    )


def test_the_erp_refusing_the_products_still_serves_the_prices(
    client: TestClient, signed_in: dict[str, str], state: SystemState
):
    state.set_scenario("erp-refuses-products", Setting(on=True))

    assert client.get(PRICES, headers=signed_in).status_code == 200
