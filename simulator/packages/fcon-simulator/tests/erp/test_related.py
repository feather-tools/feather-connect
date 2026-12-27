"""Tests of a product's and a price's related records, read with `$expand` (issue 124, design decision 10; task 3.1).

ERP 1 keeps flat entries and builds SAP's related records from them: a product's description,
sales areas, tax classification and units of measure with their barcodes; a price's condition
record. Spec: erp-simulator, "A product's details come with it when asked".
"""

from typing import Any

import pytest
from erp_calls import PRICES, PRODUCTS, one, sign_in
from fastapi.testclient import TestClient

from fcon_simulator.erp.related import product_related, sales_areas

SERVICE = "http://testserver/http/fcon/read/sap/opu/odata/sap/API_PRODUCT_SRV/"


@pytest.fixture
def signed_in(client: TestClient) -> dict[str, str]:
    return sign_in(client)


def espresso(client: TestClient, signed_in: dict[str, str], expand: str) -> dict[str, Any]:
    answer = client.get(one(PRODUCTS, "FG-1001"), params={"$expand": expand}, headers=signed_in)
    assert answer.status_code == 200, answer.text
    return answer.json()["d"]


def test_the_description_comes_in_english(client: TestClient, signed_in: dict[str, str]):
    product = espresso(client, signed_in, "to_Description")

    assert product["to_Description"] == {
        "results": [
            {
                "__metadata": {
                    "uri": f"{SERVICE}A_ProductDescription(Product='FG-1001',Language='EN')",
                    "type": "API_PRODUCT_SRV.A_ProductDescriptionType",
                },
                "Product": "FG-1001",
                "Language": "EN",
                "ProductDescription": "Espresso machine",
            }
        ]
    }


def test_each_sales_area_comes_with_its_sales_status(client: TestClient, signed_in: dict[str, str]):
    product = espresso(client, signed_in, "to_SalesDelivery")

    areas = product["to_SalesDelivery"]["results"]
    assert [{name: value for name, value in area.items() if name != "__metadata"} for area in areas] == [
        {"Product": "FG-1001", "ProductSalesOrg": "1000", "ProductDistributionChnl": "10", "ProductSalesStatus": "",
         "IsMarkedForDeletion": False},
        {"Product": "FG-1001", "ProductSalesOrg": "2000", "ProductDistributionChnl": "10", "ProductSalesStatus": "02",
         "IsMarkedForDeletion": False},
    ]  # fmt: skip
    assert areas[1]["__metadata"]["uri"] == (
        f"{SERVICE}A_ProductSalesDelivery(Product='FG-1001',ProductSalesOrg='2000',ProductDistributionChnl='10')"
    )


def test_the_tax_classification_comes_for_india(client: TestClient, signed_in: dict[str, str]):
    product = espresso(client, signed_in, "to_ProductSalesTax")

    tax = product["to_ProductSalesTax"]["results"][0]
    assert {name: value for name, value in tax.items() if name != "__metadata"} == {
        "Product": "FG-1001",
        "Country": "IN",
        "TaxCategory": "JOIG",
        "TaxClassification": "1",
    }
    assert tax["__metadata"]["type"] == "API_PRODUCT_SRV.A_ProductSalesTaxType"


def test_the_unit_of_measure_comes_without_its_barcodes_unless_they_are_named(
    client: TestClient, signed_in: dict[str, str]
):
    product = espresso(client, signed_in, "to_ProductUnitsOfMeasure")

    assert product["to_ProductUnitsOfMeasure"]["results"] == [
        {
            "__metadata": {
                "uri": f"{SERVICE}A_ProductUnitsOfMeasure(Product='FG-1001',AlternativeUnit='PC')",
                "type": "API_PRODUCT_SRV.A_ProductUnitsOfMeasureType",
            },
            "Product": "FG-1001",
            "AlternativeUnit": "PC",
            "QuantityNumerator": "1",
            "QuantityDenominator": "1",
            "GlobalTradeItemNumber": "8900000010011",
        }
    ]


def test_the_barcode_comes_under_the_unit_of_measure_marked_main(client: TestClient, signed_in: dict[str, str]):
    product = espresso(client, signed_in, "to_ProductUnitsOfMeasure/to_InternationalArticleNumber")

    unit = product["to_ProductUnitsOfMeasure"]["results"][0]
    assert unit["to_InternationalArticleNumber"] == {
        "results": [
            {
                "__metadata": {
                    "uri": f"{SERVICE}A_ProductUnitsOfMeasureEAN(Product='FG-1001',AlternativeUnit='PC',"
                    "ConsecutiveNumber='1')",
                    "type": "API_PRODUCT_SRV.A_ProductUnitsOfMeasureEANType",
                },
                "Product": "FG-1001",
                "AlternativeUnit": "PC",
                "ConsecutiveNumber": "1",
                "ProductStandardID": "8900000010011",
                "InternationalArticleNumberCat": "HE",
                "IsMainGlobalTradeItemNumber": True,
            }
        ]
    }


def test_a_list_read_expands_several_related_records_at_once(client: TestClient, signed_in: dict[str, str]):
    expand = (
        "to_Description,to_SalesDelivery, to_ProductSalesTax,to_ProductUnitsOfMeasure/to_InternationalArticleNumber"
    )

    answer = client.get(PRODUCTS, params={"$expand": expand}, headers=signed_in)

    product = answer.json()["d"]["results"][1]
    assert {name for name in product if name.startswith("to_")} == {
        "to_Description",
        "to_SalesDelivery",
        "to_ProductSalesTax",
        "to_ProductUnitsOfMeasure",
    }
    assert product["to_SalesDelivery"]["results"][0]["ProductSalesOrg"] == "1000"


def test_a_related_record_not_named_is_left_out(client: TestClient, signed_in: dict[str, str]):
    product = espresso(client, signed_in, "to_ProductSalesTax")

    assert [name for name in product if name.startswith("to_")] == ["to_ProductSalesTax"]


def test_an_expand_of_another_related_record_is_refused_naming_it(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS, params={"$expand": "to_Description,to_Plant"}, headers=signed_in)

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (
        400,
        (
            "$expand can only name to_Description, to_ProductSalesTax, to_ProductUnitsOfMeasure, "
            "to_ProductUnitsOfMeasure/to_InternationalArticleNumber, to_SalesDelivery, not 'to_Plant'."
        ),
    )


def test_a_price_comes_with_its_condition_record(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(PRICES, "0000001007"), params={"$expand": "to_SlsPrcgConditionRecord"}, headers=signed_in)

    price = answer.json()["d"]
    assert price["to_SlsPrcgConditionRecord"] == {
        "__metadata": {
            "uri": "http://testserver/http/fcon/read/sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/"
            "A_SlsPrcgConditionRecord('0000001007')",
            "type": "API_SLSPRICINGCONDITIONRECORD_SRV.A_SlsPrcgConditionRecordType",
        },
        "ConditionRecord": "0000001007",
        "ConditionType": "PPR0",
        "ConditionRateValue": "339.00",
        "ConditionCurrency": "INR",
        "ConditionQuantity": "1",
        "ConditionQuantityUnit": "PC",
        "ConditionIsDeleted": False,
    }
    assert (price["SalesOrganization"], price["ConditionRateValue"]) == ("2000", "339.00")  # the flat fields stay


def test_a_product_with_no_barcode_has_none_under_its_unit_of_measure():
    entry: dict[str, str | int] = {"Product": "FG-9", "BaseUnit": "PC", "SalesAreas": "1000/10"}

    related = product_related(
        entry, "http://erp/", frozenset({"to_ProductUnitsOfMeasure/to_InternationalArticleNumber"})
    )

    units: Any = related["to_ProductUnitsOfMeasure"]
    assert units["results"][0]["to_InternationalArticleNumber"] == {"results": []}
    assert units["results"][0]["GlobalTradeItemNumber"] == ""


@pytest.mark.parametrize(
    ("text", "areas"),
    [
        ("1000/10", [("1000", "10", "")]),
        ("1000/10, 2000/10:02", [("1000", "10", ""), ("2000", "10", "02")]),
        (" 3000/20 :01 ,", [("3000", "20", "01")]),
        ("4000", [("4000", "", "")]),
        ("", []),
    ],
    ids=["one", "two-one-with-a-status", "spaces-and-a-trailing-comma", "no-channel", "none"],
)
def test_the_sales_areas_text_is_read_area_by_area(text: str, areas: list[tuple[str, str, str]]):
    assert sales_areas(text) == areas


def test_an_expand_of_the_sales_delivery_s_own_tax_name_is_refused(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS, params={"$expand": "to_SalesTax"}, headers=signed_in)

    assert answer.status_code == 400  # A_Product's tax classifications are to_ProductSalesTax


def test_a_related_record_link_encodes_its_key_inside_the_quotes():
    entry: dict[str, str | int] = {"Product": "FG#1 00", "ProductDescription": "Frothing jug"}

    related: Any = product_related(entry, "http://erp/", frozenset({"to_Description"}))

    assert related["to_Description"]["results"][0]["__metadata"]["uri"] == (
        "http://erp/sap/opu/odata/sap/API_PRODUCT_SRV/A_ProductDescription(Product='FG%231%2000',Language='EN')"
    )
