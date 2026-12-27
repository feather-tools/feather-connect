"""A connection's page whose write side takes the read side's client, through the whole app (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1, 2 and 4. "shop-flows 1.0" posts its sales through
"shop-erp" in the pages' own tenant, its read side set in full and its write side's addresses
only: the write side's client id and client secret show as the read side's, the secret only while
it was saved for the write side's addresses, and the write side's own client secret is cleared on
the page. The page never holds a secret's value.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, page, signed_in
from read_client_kit import ERP, KEY, WRITE_SECRET, given_erp, set_secret_value

from fcon_server.gate import FORM_TOKEN_FIELD

pytestmark = pytest.mark.database

PAGE = f"/connections/{ERP}"
WRITE_SECRET_PATH = f"{PAGE}/secrets/write.client-secret"


@pytest.fixture
def site(empty_database_url: str) -> Site:
    site = a_site(empty_database_url)
    given_erp(site.store, site.context)
    return site


@pytest.fixture
def operator(site: Site) -> Iterator[TestClient]:
    with signed_in(site, key=KEY) as client:
        yield client


def post(client: TestClient, path: str, **fields: str | int):
    token = page(client, PAGE).select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None
    return client.post(path, data={FORM_TOKEN_FIELD: str(token["value"]), **{k: str(v) for k, v in fields.items()}})


def test_clearing_the_write_sides_own_client_secret_leads_back_to_the_page(site: Site, operator: TestClient) -> None:
    set_secret_value(site.store, site.context, "write.client-secret", WRITE_SECRET)

    answer = post(operator, WRITE_SECRET_PATH, change="clear", reason="one client again", version=1)

    assert (answer.status_code, answer.headers["location"]) == (303, f"{PAGE}?changed=write.client-secret")


def test_clearing_the_read_sides_client_secret_is_refused_on_the_page(operator: TestClient) -> None:
    answer = post(operator, f"{PAGE}/secrets/read.client-secret", change="clear", reason="tidy", version=1)

    assert alert_of(answer) == (
        400,
        "Only the write side's client secret can be cleared: the write side then uses the read side's.",
    )
