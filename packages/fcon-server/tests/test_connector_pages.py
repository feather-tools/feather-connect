"""The Connectors pages through the whole app, signed in (connector-packages, design decision 8).

The list and a package's page for an operator and for a viewer; the list with no package in use;
not found for a package no recorded code uses; the sign-in page for someone signed out. A flow
package using the till package is recorded in the pages' own tenant of a database of the test's own.
"""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from connector_packages_kit import shop
from fastapi.testclient import TestClient

from fcon_server.app import create_app
from fcon_server.catalog.recording import record
from fcon_server.run_views import MENU
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"
PAGE = "/connectors/fcon-connector-till/1.2"


@dataclass(frozen=True)
class Site:
    """The test's database, with an operator "olive" and a viewer "vera"; its store to record with."""

    url: str
    store: Store
    context: Context

    def records(self, *, uses_till: bool = True) -> None:
        """Records shop-flows 1.0, reading and writing through the till package, or not."""
        record(self.store, Caller(self.context, Role.DEVELOPER), shop(till=None) if not uses_till else shop())


@pytest.fixture
def site(empty_database_url: str) -> Site:
    url = empty_database_url
    upgrade(url, SystemClock())
    store = Store(OneConnectionEach(url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    admin = Caller(context, Role.ADMINISTRATOR)
    add_user(store, admin, NewUser("olive", PASSWORD, Role.OPERATOR))
    add_user(store, admin, NewUser("vera", PASSWORD, Role.VIEWER))
    with psycopg.connect(url) as connection:
        connection.execute("UPDATE fcon.user SET must_choose_password = false")
    return Site(url, store, context)


@contextmanager
def signed_in(site: Site, name: str | None) -> Generator[TestClient]:
    """A client of the whole app, signed in as `name` (or no one); it does not follow redirects."""
    app = create_app(site.url, keys=KEYS, secure_cookies=False, pool_size=1)
    with TestClient(app, follow_redirects=False) as client:
        if name is not None:
            form = BeautifulSoup(client.get("/sign-in").text, "html.parser")
            token = form.find("input", attrs={"name": "sign_in_token"})
            assert isinstance(token, Tag)
            client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": token["value"]})
        yield client


@pytest.fixture
def operator(site: Site) -> Iterator[TestClient]:
    with signed_in(site, "olive") as client:
        yield client


def page(client: TestClient, path: str) -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return BeautifulSoup(answer.text, "html.parser")


def words(shown: BeautifulSoup, selector: str) -> list[str]:
    return [" ".join(each.get_text(" ", strip=True).split()) for each in shown.select(selector)]


def table(shown: BeautifulSoup, caption: str) -> list[list[str]]:
    """The rows of the table captioned `caption`, each its cells' words."""
    for found in shown.select("table"):
        if found.caption is not None and found.caption.get_text(strip=True) == caption:
            return [
                [" ".join(cell.get_text(" ", strip=True).split()) for cell in line.select(":scope > th, :scope > td")]
                for line in found.select("tbody tr")
            ]
    raise AssertionError(f"no table {caption}")


def test_the_list_shows_each_package_in_use(site: Site, operator: TestClient) -> None:
    site.records()

    shown = page(operator, "/connectors")

    assert table(shown, "Connector packages") == [["Connector for Till", "1.2", "1", "2", "shop-flows 1.0"]]
    assert [link["href"] for link in shown.select("table a")] == [PAGE]


def test_the_sidebar_shows_connectors_after_connections_marked_on_both_pages(site: Site, operator: TestClient) -> None:
    site.records()

    for path in ("/connectors", PAGE):
        shown = page(operator, path)
        assert words(shown, ".sidebar a") == [text for text, _path in MENU]
        assert words(shown, ".sidebar [aria-current=page]") == ["Connectors"]


def test_with_no_package_in_use_the_list_says_so_and_names_the_command(site: Site, operator: TestClient) -> None:
    site.records(uses_till=False)

    shown = page(operator, "/connectors")

    assert shown.select("table") == []
    assert words(shown, "main code") == ["fcon connectors list"]
    assert "No connector package is in use" in " ".join(words(shown, "main p"))


def test_a_package_s_page_says_what_it_can_do_and_what_uses_it(site: Site, operator: TestClient) -> None:
    site.records()

    shown = page(operator, PAGE)

    assert words(shown, "h1") == ["Connector for Till"]
    about = {label: text for label, text in table(shown, "About")}
    assert (about["Version"], about["Connection"], about["Limits"]) == ("1.2", "shop-till", "100 calls a minute")
    assert (about["Used by"], about["Flows"]) == ("shop-flows 1.0", "shop-flows.prices-out")
    assert [link["href"] for link in shown.select("table.about a")] == ["/connections/shop-till"]


def test_a_package_s_page_lists_its_streams_and_operations(site: Site, operator: TestClient) -> None:
    site.records()

    shown = page(operator, PAGE)

    assert table(shown, "Streams") == [["invoices", "invoice_id", "changes since a time, by updated_at", "lookback"]]
    assert table(shown, "Operations") == [
        ["prices", "sku", "because it updates by key", "applied", "price_list"],
        ["stock", "sku", "not said", "skipped", "nothing"],
    ]


def test_a_viewer_sees_both_pages(site: Site) -> None:
    site.records()

    with signed_in(site, "vera") as viewer:
        assert table(page(viewer, "/connectors"), "Connector packages")[0][0] == "Connector for Till"
        assert words(page(viewer, PAGE), "h1") == ["Connector for Till"]


@pytest.mark.parametrize("path", ["/connectors/fcon-connector-till/1.3", "/connectors/fcon-connector-other/1.2"])
def test_a_package_not_in_use_is_not_found(site: Site, operator: TestClient, path: str) -> None:
    site.records()

    answer = operator.get(path)

    assert answer.status_code == 404
    assert "Page not found" in answer.text


def test_a_package_no_longer_in_use_is_not_listed_and_not_found(site: Site, operator: TestClient) -> None:
    site.records()
    record(site.store, Caller(site.context, Role.DEVELOPER), shop("1.1", till=None))

    assert page(operator, "/connectors").select("table") == []
    assert operator.get(PAGE).status_code == 404


@pytest.mark.parametrize("path", ["/connectors", PAGE])
def test_someone_signed_out_is_sent_to_sign_in(site: Site, path: str) -> None:
    site.records()

    with signed_in(site, None) as nobody:
        answer = nobody.get(path)

    assert answer.status_code == 303
    assert answer.headers["location"].startswith("/sign-in")
