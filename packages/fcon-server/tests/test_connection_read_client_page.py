"""A connection's page whose write side takes the read side's client, through the whole app (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1, 2 and 4. "shop-flows 1.0" posts its sales through
"shop-erp" in the pages' own tenant, its read side set in full and its write side's addresses
only: the write side's client id and client secret show as the read side's, the secret only while
it was saved for the write side's addresses, and the write side's own client secret is cleared on
the page. The page never holds a secret's value.
"""

from collections.abc import Iterator

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, page, row, signed_in, words
from read_client_kit import (
    ERP,
    KEY,
    OTHER_TOKEN_URL,
    READ_CLIENT,
    READ_SECRET,
    WRITE_CLIENT,
    WRITE_SECRET,
    given_erp,
    set_secret_value,
    set_value,
)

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


def form_of_row(shown: BeautifulSoup, name: str) -> Tag:
    """The Clear form in the row of the setting or secret `name`."""
    for line in shown.select("tbody tr"):
        header = line.select_one("th")
        if header is not None and header.get_text(strip=True) == name:
            form = line.select_one("form:has(input[name=change][value=clear])")
            assert form is not None, f"no Clear in the row {name}"
            return form
    raise AssertionError(f"no row {name}")


def fields_of(form: Tag) -> dict[str, str]:
    return {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}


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


def test_the_write_sides_client_id_shows_as_the_read_sides(operator: TestClient) -> None:
    assert row(page(operator, PAGE), "write.client_id")[1:3] == [READ_CLIENT, "read side"]


def test_the_write_sides_client_secret_shows_as_the_read_sides(operator: TestClient) -> None:
    cells = row(page(operator, PAGE), "write.client-secret")

    assert (cells[1], cells[3]) == ("Set the read side's", "Set its own")


def test_a_write_side_at_another_token_address_shows_its_client_secret_not_set(
    site: Site, operator: TestClient
) -> None:
    set_value(site.store, site.context, "write.token_url", OTHER_TOKEN_URL)

    assert row(page(operator, PAGE), "write.client-secret")[1] == "Not set the read side's is for other addresses"


def test_the_page_never_holds_the_read_sides_secret(operator: TestClient) -> None:
    assert READ_SECRET not in operator.get(PAGE).text


def test_clearing_the_write_sides_own_client_secret_on_the_page_brings_back_the_read_sides(
    site: Site, operator: TestClient
) -> None:
    set_secret_value(site.store, site.context, "write.client-secret", WRITE_SECRET)
    shown = page(operator, PAGE)
    form = form_of_row(shown, "write.client-secret")

    operator.post(str(form["action"]), data=fields_of(form) | {"reason": "one client again"})

    assert row(page(operator, PAGE), "write.client-secret")[1] == "Set the read side's"


def test_clearing_the_write_sides_own_client_id_on_the_page_brings_back_the_read_sides(
    site: Site, operator: TestClient
) -> None:
    set_value(site.store, site.context, "write.client_id", WRITE_CLIENT)
    shown = page(operator, PAGE)
    form = form_of_row(shown, "write.client_id")

    operator.post(str(form["action"]), data=fields_of(form) | {"reason": "one client again"})

    assert row(page(operator, PAGE), "write.client_id")[1:3] == [READ_CLIENT, "read side"]


def test_the_read_sides_client_secret_has_no_clear(operator: TestClient) -> None:
    assert row(page(operator, PAGE), "read.client-secret")[3] == "Replace"


def test_the_write_sides_sign_in_says_it_uses_the_same_client(operator: TestClient) -> None:
    assert words(page(operator, PAGE), ".sign-in[data-side=write]") == [
        "not signed in yet, same client as the read side"
    ]
