"""The package's allow-list: the calls each iFlow entry point lets through, and the iFlow version it needs (design 4).

Spec: sap-s4-cpi-connector, "Reads go only through the read entry point" and "Postings go only
through the write entry point"; design.md, Threats (a flow's code reaching another SAP API, a
leaked write credential).
"""

import pytest

from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST

PRODUCTS = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
SALES_ORDERS = "sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder"


def test_the_read_entry_point_lets_through_the_products_the_prices_and_each_apis_metadata():
    assert ALLOW_LIST.read == (
        "GET sap/opu/odata/sap/API_PRODUCT_SRV/A_Product",
        "GET sap/opu/odata/sap/API_PRODUCT_SRV/$metadata",
        "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord",
        "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity",
        "GET sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/$metadata",
    )


def test_the_write_entry_point_lets_through_the_sales_orders_and_goods_movements_to_post_and_look_up():
    assert ALLOW_LIST.write == (
        "GET sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
        "POST sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
        "GET sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
        "POST sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
    )


def test_the_package_needs_the_iflow_version_1_1_0():
    assert ALLOW_LIST.iflow_version == "1.1.0"


@pytest.mark.parametrize(
    "path", [PRODUCTS, f"{PRODUCTS}?$top=1", "_info"], ids=["entity-set", "with-a-query", "the-iflows-info"]
)
def test_a_read_on_the_list_is_allowed(path: str):
    assert ALLOW_LIST.allows("read", "GET", path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PATCH", PRODUCTS),
        ("POST", PRODUCTS),
        ("GET", "sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder"),
        ("GET", f"{PRODUCTS}X"),
        ("GET", f"{PRODUCTS}('FG-1001')/to_Description"),
        ("GET", f"../{PRODUCTS}"),
        ("GET", f"{PRODUCTS}('X')"),
        ("GET", f"{PRODUCTS}('/../../API_BUSINESS_PARTNER/A_BusinessPartner')"),
        ("GET", "sap/opu/odata/sap/API_PRODUCT_SRV/../API_PRODUCT_SRV/A_Product"),
        ("GET", "sap/opu/odata/sap/API_PRODUCT_SRV//A_Product"),
        ("GET", "sap/opu/odata/sap/API_PRODUCT_SRV%2FA_Product"),
    ],
    ids=[
        "a-change",
        "a-post",
        "another-api",
        "a-longer-name",
        "a-navigation",
        "a-path-going-up",
        "a-key",
        "a-key-going-up",
        "dot-dot",
        "a-double-slash",
        "an-encoded-slash",
    ],
)
def test_a_call_off_the_read_list_is_refused(method: str, path: str):
    assert not ALLOW_LIST.allows("read", method, path)


def test_the_write_entry_point_refuses_a_read_of_the_products():
    assert not ALLOW_LIST.allows("write", "GET", PRODUCTS)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PATCH", SALES_ORDERS),
        ("POST", f"{SALES_ORDERS}('1000000001')"),
        ("POST", f"{SALES_ORDERS}('1000000001')/to_Item"),
        ("DELETE", SALES_ORDERS),
    ],
    ids=["a-change", "a-post-to-one", "a-post-to-a-navigation", "a-delete"],
)
def test_a_call_off_the_write_list_is_refused(method: str, path: str):
    assert not ALLOW_LIST.allows("write", method, path)
