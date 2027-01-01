"""A sign-in secret's form on a connection's page while its side's addresses change, through the whole app (issue 159).

refuse-stale-secret-form design decisions 1 to 4. "shop-flows 1.0" posts its sales through
"shop-erp", the write side's addresses set and its own client secret not. The form carries the
fingerprint of the addresses the page shows; a save whose side's addresses changed since is
refused (409), saying so, and keeps nothing.
"""

import logging
from collections.abc import Iterator

import psycopg
import pytest
from bs4 import Tag
from fastapi.testclient import TestClient
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, page, signed_in, soup
from read_client_kit import ERP, KEY, WRITE_SECRET, given_erp, set_secret_value, set_value

pytestmark = pytest.mark.database

PAGE = f"/connections/{ERP}"
OTHER_BASE_URL = "https://other.example.test/api"
OPEN_FORM = "form:has(input[name=value][type=password])"
ANOTHER_SECRET = "an0th3r-cl13nt-s3cr3t"
ADDRESSES_CHANGED = (
    "The addresses of shop-erp's write side were changed by someone else since you opened this form. "
    "Nothing was saved. Check the addresses, then enter the secret again."
)


@pytest.fixture
def site(empty_database_url: str) -> Site:
    site = a_site(empty_database_url)
    given_erp(site.store, site.context)
    return site


@pytest.fixture
def operator(site: Site) -> Iterator[TestClient]:
    with signed_in(site, key=KEY) as client:
        yield client


def opened_form(client: TestClient) -> Tag:
    """The form of the write side's client secret, opened on the connection's page."""
    form = page(client, f"{PAGE}?secret=write.client-secret").select_one(OPEN_FORM)
    assert form is not None, "no open form for the secret"
    return form


def save(client: TestClient, form: Tag, value: str = WRITE_SECRET, reason: str = "a write client") -> Response:
    """Posts the form as the browser does, with its hidden fields and what the operator typed."""
    hidden = {str(each["name"]): str(each["value"]) for each in form.select("input[type=hidden]")}
    return client.post(str(form["action"]), data={**hidden, "value": value, "reason": reason})


def set_secrets(site: Site) -> list[str]:
    """The names of the connection's secrets that are set."""
    with psycopg.connect(site.url) as connection:
        return [name for (name,) in connection.execute("SELECT secret FROM fcon.connection_secret ORDER BY secret")]


def refusals(site: Site) -> list[tuple[str, str]]:
    """What each refused change of a secret was to, and why, as the audit log keeps it."""
    with psycopg.connect(site.url) as connection:
        return connection.execute(
            "SELECT row_key, reason FROM fcon.audit WHERE action = 'refused' AND table_name = 'fcon.connection_secret'"
        ).fetchall()


def test_a_save_while_the_addresses_stay_the_same_is_kept(site: Site, operator: TestClient) -> None:
    answer = save(operator, opened_form(operator))

    assert answer.status_code == 303
    assert "write.client-secret" in set_secrets(site)


def test_a_save_after_the_base_address_changed_is_refused_saying_so(site: Site, operator: TestClient) -> None:
    form = opened_form(operator)
    set_value(site.store, site.context, "write.base_url", OTHER_BASE_URL)

    assert alert_of(save(operator, form)) == (409, ADDRESSES_CHANGED)


def test_a_form_opened_again_after_another_refusal_keeps_the_addresses_first_read(
    site: Site, operator: TestClient
) -> None:
    form = opened_form(operator)
    set_value(site.store, site.context, "write.base_url", OTHER_BASE_URL)
    again = soup(save(operator, form, reason="").text).select_one(OPEN_FORM)
    assert again is not None, "the refused form did not open again"

    assert alert_of(save(operator, again)) == (409, ADDRESSES_CHANGED)


def test_a_secret_removed_by_the_new_address_and_entered_again_is_refused(site: Site, operator: TestClient) -> None:
    set_secret_value(site.store, site.context, "write.client-secret", WRITE_SECRET)
    form = opened_form(operator)
    set_value(site.store, site.context, "write.base_url", OTHER_BASE_URL)
    set_secret_value(site.store, site.context, "write.client-secret", ANOTHER_SECRET)  # at version 1 again

    assert alert_of(save(operator, form)) == (409, ADDRESSES_CHANGED)


def test_a_secret_the_new_address_removed_is_refused_naming_the_addresses(site: Site, operator: TestClient) -> None:
    set_secret_value(site.store, site.context, "write.client-secret", WRITE_SECRET)
    form = opened_form(operator)
    set_value(site.store, site.context, "write.base_url", OTHER_BASE_URL)

    assert alert_of(save(operator, form)) == (409, ADDRESSES_CHANGED)


def test_a_save_that_names_no_addresses_is_refused_and_keeps_nothing(site: Site, operator: TestClient) -> None:
    form = opened_form(operator)
    named = form.select_one("input[name=addresses]")
    assert named is not None
    named.decompose()

    assert alert_of(save(operator, form)) == (409, ADDRESSES_CHANGED)
    assert set_secrets(site) == ["read.client-secret"]


def test_the_refusal_is_audited_and_logged_naming_the_secret_never_its_value(
    site: Site, operator: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    form = opened_form(operator)
    set_value(site.store, site.context, "write.base_url", OTHER_BASE_URL)

    with caplog.at_level(logging.INFO, logger="fcon.connections"):
        save(operator, form)

    [refused] = refusals(site)
    [line] = [each.getMessage() for each in caplog.records if each.name == "fcon.connections"]
    assert refused == (f"{ERP}/write.client-secret", ADDRESSES_CHANGED[0].lower() + ADDRESSES_CHANGED[1:])
    assert "write.client-secret of shop-erp: the addresses of shop-erp's write side were changed" in line
    assert WRITE_SECRET not in line
