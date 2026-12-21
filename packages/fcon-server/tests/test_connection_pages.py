"""The Connections pages through the whole app, signed in (connection-pages, design decisions 1 to 4).

The list and a connection's page for an operator; refused for a viewer; Edit, Clear and Set a
secret answered with a redirect back, or with the page and the refusal's text (400, or 409 when
changed since read); not found for an unknown connection. "shop-flows 1.0" is recorded in the
pages' own tenant of a database of the test's own.
"""

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from connections_kit import API_KEY, CODE_BASE_ADDRESS, ERP, ERP_ORDERS, KEY_TEXT, SECRET_VALUE, developer, shop
from connections_kit import operator as operator_of
from fastapi.testclient import TestClient

import fcon_sdk as fc
from fcon_sdk.boundary.self_check import CheckLine
from fcon_sdk.kit import OAuth2
from fcon_server.app import create_app
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, record_test, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.gate import FORM_TOKEN_FIELD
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
from fcon_server.worker.heartbeats import Hosted, start_worker, stop_worker

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"
PAGE = f"/connections/{ERP}"
BASE_ADDRESS = f"{PAGE}/settings/base_address"
SECRET = f"{PAGE}/secrets/{API_KEY}"
TEST_ADDRESS = "https://erp-test.example.test/api"


class PosConnection(fc.Settings):
    """A side of a POS, which signs in with OAuth2: its addresses, its client details, its refresh token."""

    base_url: str = "https://pos.example.test/api"
    token_url: str = "https://pos.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


def signing_in_shop() -> PackageDefinitions:
    """stock-flows 1.0: its invoices read through `shop-pos`, whose package signs in by refresh token."""
    sign_in = OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
    )
    schema = sign_in.marked(PosConnection.schema())
    source = {"class": "pos.Invoices", "described": {}, "settings_schema": schema, "connection": "shop-pos"}
    source |= {"side": "read", "sign_in": sign_in.as_json()}
    datasets = [{"name": "stock-flows.invoices", "key": ["id"], "source": source}]
    return read_definitions({"package": "stock-flows", "version": "1.0", "datasets": datasets})


@dataclass(frozen=True)
class Site:
    """The test's database, with shop-flows recorded, an operator "olive" and a viewer "vera"."""

    url: str


@pytest.fixture
def site(empty_database_url: str) -> Site:
    url = empty_database_url
    upgrade(url, SystemClock())
    store = Store(OneConnectionEach(url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    admin = Caller(context, Role.ADMINISTRATOR)
    add_user(store, admin, NewUser("ann", PASSWORD))
    add_user(store, admin, NewUser("olive", PASSWORD, Role.OPERATOR))
    add_user(store, admin, NewUser("vera", PASSWORD, Role.VIEWER))
    with psycopg.connect(url) as connection:
        connection.execute("UPDATE fcon.user SET must_choose_password = false")
    record(store, developer(context), shop())
    return Site(url)


@contextmanager
def signed_in(site: Site, name: str, *, key: EncryptionKey | None = None) -> Generator[TestClient]:
    """A client of the whole app, its pool open, signed in as `name`; it does not follow redirects."""
    app = create_app(site.url, keys=KEYS, secure_cookies=False, pool_size=1, encryption_key=key)
    with TestClient(app, follow_redirects=False) as client:
        form = BeautifulSoup(client.get("/sign-in").text, "html.parser")
        token = form.find("input", attrs={"name": "sign_in_token"})
        assert isinstance(token, Tag)
        client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": token["value"]})
        yield client


@pytest.fixture
def operator(site: Site) -> Iterator[TestClient]:
    with signed_in(site, "olive", key=EncryptionKey(KEY_TEXT)) as client:
        yield client


@pytest.fixture
def viewer(site: Site) -> Iterator[TestClient]:
    with signed_in(site, "vera") as client:
        yield client


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def page(client: TestClient, path: str) -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return soup(answer.text)


def words(shown: BeautifulSoup, selector: str) -> list[str]:
    return [" ".join(each.get_text(" ", strip=True).split()) for each in shown.select(selector)]


def row(shown: BeautifulSoup, caption: str, name: str) -> list[str]:
    """The cells of the row of the table captioned `caption` whose first cell is `name`."""
    for table in shown.select("table"):
        if table.caption is not None and table.caption.get_text(strip=True) == caption:
            for line in table.select("tbody tr"):
                cells = [
                    " ".join(cell.get_text(" ", strip=True).split()) for cell in line.select(":scope > th, :scope > td")
                ]
                if cells[0] == name:
                    return cells
    raise AssertionError(f"no row {name} in the table {caption}")


def post(client: TestClient, path: str, **fields: str | int):
    token = page(client, PAGE).select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None
    return client.post(path, data={FORM_TOKEN_FIELD: str(token["value"]), **{k: str(v) for k, v in fields.items()}})


# -- seeing --------------------------------------------------------------------------------


def test_the_list_shows_each_connection_with_what_uses_it(operator: TestClient) -> None:
    shown = page(operator, "/connections")

    assert row(shown, "Connections", ERP) == [ERP, "shop-flows.prices", "2 of 3 set", "0 of 1 set", "No test yet"]
    assert [link["href"] for link in shown.select("table a")] == [f"/connections/{ERP_ORDERS}", PAGE]


def test_the_sidebar_leads_to_the_connections(operator: TestClient) -> None:
    assert words(page(operator, "/connections"), ".sidebar [aria-current=page]") == ["Connections"]


def test_a_connection_s_page_shows_each_value_and_its_source(operator: TestClient) -> None:
    shown = page(operator, PAGE)

    assert row(shown, "Settings", "base_address")[:3] == ["base_address", CODE_BASE_ADDRESS, "code"]
    assert row(shown, "Secrets", API_KEY)[:3] == [API_KEY, "Not set", ""]


@pytest.mark.parametrize("path", ["/connections", PAGE], ids=["list", "connection"])
def test_a_viewer_is_refused_the_connections(viewer: TestClient, path: str) -> None:
    answer = viewer.get(path)

    assert answer.status_code == 403
    assert ERP not in answer.text


def test_an_unknown_connection_is_not_found(operator: TestClient) -> None:
    assert operator.get("/connections/nobody").status_code == 404


def test_the_edit_form_reads_the_version_and_does_not_require_a_reason(operator: TestClient) -> None:
    form = page(operator, f"{PAGE}?edit=base_address").select_one(f"form[action='{BASE_ADDRESS}']")

    assert form is not None
    version = form.select_one("input[name=version]")
    reason = form.select_one("input[name=reason]")
    assert version is not None and version["value"] == "0"
    assert reason is not None and not reason.has_attr("required")


# -- changing a setting -------------------------------------------------------------------------


def test_a_saved_edit_leads_back_to_the_page_saying_what_changed(operator: TestClient) -> None:
    answer = post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="the test system", version=0)

    assert (answer.status_code, answer.headers["location"]) == (303, f"{PAGE}?changed=base_address")


def test_a_saved_edit_shows_the_operator_as_the_source(operator: TestClient) -> None:
    post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="the test system", version=0)

    cells = row(page(operator, PAGE), "Settings", "base_address")
    assert cells[1] == TEST_ADDRESS and cells[2].startswith("operator: user:")


def test_an_edit_without_a_reason_is_refused_on_the_page(operator: TestClient) -> None:
    answer = post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="", version=0)

    shown = soup(answer.text)
    assert answer.status_code == 400
    assert "needs a reason" in " ".join(words(shown, "[role=alert]"))
    assert row(shown, "Settings", "base_address")[1:3] == [CODE_BASE_ADDRESS, "code"]


def test_a_refused_edit_opens_its_form_again_with_what_was_typed(operator: TestClient) -> None:
    shown = soup(post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="", version=0).text)

    value = shown.select_one(f"form[action='{BASE_ADDRESS}'] input[name=value]")
    assert value is not None and value["value"] == TEST_ADDRESS


def test_an_edit_of_a_value_changed_since_it_was_read_is_refused(operator: TestClient) -> None:
    post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="first", version=0)

    answer = post(operator, BASE_ADDRESS, change="set", value="https://other.example.test", reason="second", version=0)

    assert answer.status_code == 409
    assert "someone else" in " ".join(words(soup(answer.text), "[role=alert]"))
    assert row(soup(answer.text), "Settings", "base_address")[1] == TEST_ADDRESS


def test_clearing_brings_back_the_code_s_value(operator: TestClient) -> None:
    post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="trial", version=0)

    answer = post(operator, BASE_ADDRESS, change="clear", reason="the trial is over", version=1)

    assert answer.status_code == 303
    assert row(page(operator, PAGE), "Settings", "base_address")[1:3] == [CODE_BASE_ADDRESS, "code"]


def test_a_viewer_is_refused_a_change(viewer: TestClient) -> None:
    token = BeautifulSoup(viewer.get("/").text, "html.parser").select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None

    answer = viewer.post(
        BASE_ADDRESS, data={FORM_TOKEN_FIELD: str(token["value"]), "value": TEST_ADDRESS, "reason": "x", "version": "0"}
    )

    assert answer.status_code == 403


def test_a_change_to_an_unknown_connection_is_not_found(operator: TestClient) -> None:
    answer = post(operator, "/connections/nobody/settings/base_address", value="x", reason="why", version=0)

    assert answer.status_code == 404


# -- setting a secret ---------------------------------------------------------------------------------


def test_a_set_secret_shows_as_set_never_its_value(operator: TestClient) -> None:
    answer = post(operator, SECRET, value=SECRET_VALUE, reason="the trial's key", version=0)

    shown = operator.get(PAGE)
    assert answer.status_code == 303
    assert row(soup(shown.text), "Secrets", API_KEY)[1] == "Set"
    assert SECRET_VALUE not in shown.text


def test_a_refused_secret_is_never_put_back(operator: TestClient) -> None:
    answer = post(operator, SECRET, value=SECRET_VALUE, reason="", version=0)

    field = soup(answer.text).select_one(f"form[action='{SECRET}'] input[name=value]")
    assert answer.status_code == 400
    assert SECRET_VALUE not in answer.text
    assert field is not None and field["type"] == "password" and field["autocomplete"] == "new-password"


def test_a_secret_without_the_server_s_key_is_refused(site: Site) -> None:
    with signed_in(site, "olive") as client:
        answer = post(client, SECRET, value=SECRET_VALUE, reason="the trial's key", version=0)

    assert answer.status_code == 400
    assert "FCON_ENCRYPTION_KEY" in " ".join(words(soup(answer.text), "[role=alert]"))


def test_no_field_hides_a_form_s_own_address(operator: TestClient) -> None:
    shown = page(operator, f"{PAGE}?edit=base_address")
    post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="trial", version=0)
    cleared = page(operator, PAGE)

    names = {str(field["name"]) for form in (shown, cleared) for field in form.select("form input")}
    assert "action" not in names  # a field named so hides `form.action` from a page's script


def test_a_change_without_the_version_read_is_refused_and_changes_nothing(operator: TestClient) -> None:
    post(operator, BASE_ADDRESS, change="set", value=TEST_ADDRESS, reason="first", version=0)

    answer = post(operator, BASE_ADDRESS, change="set", value="https://other.example.test", reason="second")

    assert answer.status_code == 422
    assert row(page(operator, PAGE), "Settings", "base_address")[1] == TEST_ADDRESS


def test_a_name_with_a_slash_reaches_its_form(operator: TestClient) -> None:
    answer = post(operator, f"{PAGE}/secrets/erp%2Fapi-key", value=SECRET_VALUE, reason="the trial's key", version=0)

    assert answer.status_code == 400  # the service's refusal of an unknown secret, not the router's 404


# -- testing the connection (run-actions, design decisions 3 and 4) ------------------------------------


TEST = f"{PAGE}/test"


def a_worker_hosting_shop_flows(site: Site) -> Callable[[], None]:
    """Starts a worker's row hosting shop-flows 1.0; gives what stops it."""
    store = Store(OneConnectionEach(site.url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:worker", request_id="test-worker")
    worker_id = start_worker(store, context, "1.0", (Hosted("shop-flows", "1.0"),))
    return lambda: stop_worker(store, context, worker_id)


def test_the_page_shows_the_last_test_and_test_connection(operator: TestClient) -> None:
    shown = page(operator, PAGE)

    assert words(shown, ".last-test") == ["Last test: No test yet"]
    assert words(shown, "form.test button") == ["Test connection"]
    assert shown.select("meta[http-equiv=refresh]") == []


def test_the_page_shows_each_line_of_the_last_test(operator: TestClient, site: Site) -> None:
    store = Store(OneConnectionEach(site.url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-self-check")
    lines = (CheckLine("side", "read", "failed", "the ERP refused the key"), CheckLine("side", "write", "ok"))
    record_test(store, Caller(context, Role.OPERATOR), ERP, "read side: the ERP refused the key", lines)

    shown = page(operator, PAGE)

    assert words(shown, ".test-lines li") == ["read side: failed, the ERP refused the key", "write side: ok, signed in"]


def test_the_page_of_a_connection_that_signs_in_shows_each_set_sides_sign_in(operator: TestClient, site: Site) -> None:
    store = Store(OneConnectionEach(site.url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-sign-in")
    record(store, developer(context), signing_in_shop())
    set_setting(store, operator_of(context), Target("shop-pos", "read.client_id"), "shop-client")

    shown = page(operator, "/connections/shop-pos")

    assert [(line["data-side"], line.get_text(strip=True)) for line in shown.select(".sign-in")] == [
        ("read", "not signed in yet")
    ]


def test_a_test_with_a_live_worker_leads_back_to_the_page_testing(operator: TestClient, site: Site) -> None:
    a_worker_hosting_shop_flows(site)

    answer = post(operator, TEST)

    assert (answer.status_code, answer.headers["location"]) == (303, PAGE)
    shown = page(operator, PAGE)
    assert words(shown, ".testing-now") == ["Testing…"]
    assert shown.select("form.test") == []
    assert [meta["content"] for meta in shown.select("meta[http-equiv=refresh]")] == ["2"]


def test_a_test_with_no_live_worker_is_refused_on_the_page(operator: TestClient) -> None:
    answer = post(operator, TEST)

    assert answer.status_code == 409
    assert words(soup(answer.text), "[role=alert]") == [
        f"No running worker hosts a package that uses {ERP}: start a worker with such a package, then test."
    ]


def test_a_viewer_is_refused_a_test(viewer: TestClient) -> None:
    token = BeautifulSoup(viewer.get("/").text, "html.parser").select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None

    assert viewer.post(TEST, data={FORM_TOKEN_FIELD: str(token["value"])}).status_code == 403


def test_a_test_of_an_unknown_connection_is_not_found(operator: TestClient) -> None:
    assert post(operator, "/connections/nobody/test").status_code == 404


def test_a_test_no_live_worker_can_run_any_more_shows_test_connection_again(operator: TestClient, site: Site) -> None:
    stop = a_worker_hosting_shop_flows(site)
    post(operator, TEST)
    stop()

    shown = page(operator, PAGE)

    assert words(shown, "form.test button") == ["Test connection"]
    assert shown.select("meta[http-equiv=refresh]") == []
