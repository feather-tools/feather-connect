"""ERP 1's addresses, and a program's sign-in, as the ERP simulator's inner tests call them."""

from fastapi.testclient import TestClient

TOKEN = "/oauth/token"
SERVICES = "sap/opu/odata/sap/"
PRODUCTS_PATH = SERVICES + "API_PRODUCT_SRV/A_Product"
PRICES_PATH = SERVICES + "API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity"
SALES_ORDERS_PATH = SERVICES + "API_SALES_ORDER_SRV/A_SalesOrder"
MATERIAL_DOCUMENTS_PATH = SERVICES + "API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader"
READ = "/http/fcon/read/"
WRITE = "/http/fcon/write/"
PRODUCTS = READ + PRODUCTS_PATH
PRICES = READ + PRICES_PATH
CLIENT = ("fcon-test", "any-secret")  # any client id and secret sign in


def one(path: str, key: str) -> str:
    """The address of one entity of the entity set at `path`, by its key."""
    return f"{path}('{key}')"


def sign_in(client: TestClient) -> dict[str, str]:
    """Sign in with client credentials; the headers a call then sends."""
    answer = client.post(TOKEN, data={"grant_type": "client_credentials"}, auth=CLIENT)
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}
