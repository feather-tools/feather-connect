"""The Registry page through the whole app, signed in (dashboard-pages, issue 176; package-registry, design decision 6).

An administrator adds an index, its password sealed and never shown, removes one on a page that
says when libraries then come from PyPI, and sets a limit; an address holding a password is
refused without being said again. Refused below an administrator.
"""

from collections.abc import Iterator

import psycopg
import pytest
from administration_kit import elsewhere, send
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, form_of, page, row, signed_in, soup, words

from fcon_server.connections.sealing import EncryptionKey, new_key_text
from fcon_server.registry.administration import (
    LimitsChange,
    NewIndex,
    add_index,
    indexes_to_ask,
    set_limits,
    show_limits,
    show_registry,
)
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

TEAM = "https://packages.example.com/simple/"
ADD = "/registry?add=yes"
KEY = EncryptionKey(new_key_text())


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """ann, an administrator, signed in, on a server with an encryption key."""
    with signed_in(site, "ann", key=KEY) as client:
        yield client


def listed(site: Site, url: str = TEAM) -> str:
    """An index listed: the address its removal is confirmed at."""
    add_index(site.store, site.as_role(Role.ADMINISTRATOR), NewIndex(url), None)
    return f"/registry/indexes/{show_registry(site.store, site.as_role(Role.ADMINISTRATOR)).indexes[-1].id}/remove"


# -- the indexes -------------------------------------------------------------------------------


def test_with_no_index_listed_libraries_come_from_pypi(client: TestClient):
    shown = page(client, "/registry")

    assert "No index is listed: libraries come from PyPI, https://pypi.org/simple/." in words(shown, "main p")
    assert words(shown, ".tabs [aria-current=page]") == ["Registry"]


def test_an_index_added_is_listed_without_its_password(site: Site, client: TestClient):
    answer = send(client, page(client, ADD), "Add index", url=TEAM, username="ci", password="hunter2-hunter2")

    assert (answer.status_code, answer.headers["location"]) == (303, "/registry?changed=added")
    says = "The package index is added: libraries are looked for there after the others."
    assert words(page(client, answer.headers["location"]), ".notice") == [says]
    text = client.get("/registry").text
    cells = row(soup(text), TEAM)
    assert (cells[1], cells[2].endswith("by ann")) == ("ci, password set", True)
    assert "hunter2" not in text
    with site.store.transaction(site.context) as tx:
        assert indexes_to_ask(tx, KEY)[0].password == "hunter2-hunter2"


def test_an_index_says_which_credentials_it_has(site: Site, client: TestClient):
    admin = site.as_role(Role.ADMINISTRATOR)
    for name, new in {
        "a": NewIndex("https://a.example.com/"),
        "b": NewIndex("https://b.example.com/", "ci"),
        "c": NewIndex("https://c.example.com/", None, "hunter2"),
    }.items():
        add_index(site.store, admin, new, KEY)
        assert name

    assert [words(line, "td")[0] for line in page(client, "/registry").select("table")[0].select("tbody tr")] == [  # type: ignore[arg-type]
        "none",
        "ci, no password",
        "password set",
    ]


def test_an_address_holding_a_password_is_refused_and_not_said_again(client: TestClient):
    answer = send(
        client, page(client, ADD), "Add index", url="https://ci:hunter2@packages.example.com/", username="reader"
    )

    status, alert = alert_of(answer)
    assert (status, "holds a username or password" in alert) == (400, True)
    assert "hunter2" not in answer.text and "packages.example.com" not in answer.text
    form = form_of(soup(answer.text), "Add index")
    assert [field.get("value") for field in form.select("input[name=username]")] == ["reader"]


def test_an_index_listed_twice_is_refused_never_with_its_password(site: Site, client: TestClient):
    listed(site)

    answer = send(client, page(client, ADD), "Add index", url=TEAM, password="hunter2")

    assert alert_of(answer) == (409, f"The package index {TEAM} is listed already.")
    assert "hunter2" not in answer.text
    assert [field["value"] for field in soup(answer.text).select("input[name=url]")] == [TEAM]


def test_a_password_with_no_key_to_seal_it_is_refused(site: Site):
    with signed_in(site, "ann") as client:
        answer = send(client, page(client, ADD), "Add index", url=TEAM, password="hunter2")

    status, alert = alert_of(answer)
    assert (status, "FCON_ENCRYPTION_KEY" in alert, "hunter2" in answer.text) == (409, True, False)


def test_removing_the_only_index_says_where_libraries_then_come_from(site: Site, client: TestClient):
    listed(site)
    [link] = page(client, "/registry").select("tbody a[href$=remove]")
    confirm = page(client, str(link["href"]))
    assert "libraries then come from PyPI" in words(confirm, "main > p")[1]

    answer = send(client, confirm, f"Remove {TEAM}")

    assert (answer.status_code, answer.headers["location"]) == (303, "/registry?changed=removed")
    assert page(client, "/registry").select("tbody a[href$=remove]") == []


def test_an_index_removed_by_a_press_made_twice_ends_on_the_registry(site: Site, client: TestClient):
    confirm = page(client, listed(site))

    answers = [send(client, confirm, f"Remove {TEAM}") for _ in range(2)]

    assert [(each.status_code, each.headers["location"]) for each in answers] == [
        (303, "/registry?changed=removed")
    ] * 2
    assert words(page(client, "/registry?changed=removed"), ".notice") == ["The package index is removed."]
    assert [each[1] for each in site.audited("fcon.package_index")] == ["insert", "delete"]


def test_removing_one_of_two_says_nothing_of_pypi(site: Site, client: TestClient):
    listed(site, "https://pypi.org/simple/")

    assert len(words(page(client, listed(site)), "main > p")) == 1


def test_an_index_changed_since_it_was_read_is_kept(site: Site, client: TestClient):
    confirm = page(client, listed(site))
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.package_index SET row_version = row_version + 1")

    assert alert_of(send(client, confirm, f"Remove {TEAM}"))[0] == 409


def test_an_index_the_tenant_has_not_is_not_found(site: Site, client: TestClient):
    path = listed(site)
    other = elsewhere(site)
    add_index(site.store, other, NewIndex(TEAM), None)
    [theirs] = show_registry(site.store, other).indexes

    form = form_of(page(client, path), f"Remove {TEAM}")
    sent = {str(field["name"]): str(field["value"]) for field in form.select("input")}
    away = f"/registry/indexes/{theirs.id}/remove"
    assert (client.get(away).status_code, client.post(away, data=sent).status_code) == (404, 303)
    assert show_registry(site.store, other).indexes == (theirs,)
    assert len(show_registry(site.store, site.as_role(Role.ADMINISTRATOR)).indexes) == 1


@pytest.mark.parametrize("index", ["x", "%00"])
def test_an_index_s_address_that_holds_no_id_is_not_found(site: Site, client: TestClient, index: str):
    form = form_of(page(client, listed(site)), f"Remove {TEAM}")
    sent = {str(field["name"]): str(field["value"]) for field in form.select("input")}
    path = f"/registry/indexes/{index}/remove"

    assert (client.get(path).status_code, client.post(path, data=sent).status_code) == (404, 404)


def test_the_menu_marks_the_registry_on_its_page_and_on_an_index_s_removal(site: Site, client: TestClient):
    for path in ("/registry", listed(site)):
        assert words(page(client, path), ".sidebar [aria-current=page]") == ["Registry"]


def test_an_index_with_no_address_says_that_it_is_needed(client: TestClient):
    answer = send(client, page(client, "/registry?add=yes"), "Add index")

    assert alert_of(answer) == (400, "The package index's address is needed.")


# -- the limits ----------------------------------------------------------------------------------


def limit(client: TestClient, name: str, path: str = "/registry") -> list[str]:
    """The limit's value in force and what is used of it."""
    return row(page(client, path), name)[1:3]


def test_the_limits_show_what_is_in_force_and_used(client: TestClient):
    assert limit(client, "Space for packages") == ["10 GB", "0 bytes"]
    assert limit(client, "A package file's size") == ["500 MB", ""]
    assert limit(client, "Publishes an hour, for each token or user") == ["20", ""]


@pytest.mark.parametrize(
    ("edit", "name", "opened", "shown"),
    [
        ("space", "Space for packages", "10", "30 GB"),
        ("file", "A package file's size", "500", "30 MB"),
        ("publishes", "Publishes an hour, for each token or user", "20", "30"),
    ],
)
def test_a_limit_is_changed_in_its_unit(client: TestClient, edit: str, name: str, opened: str, shown: str):
    form = page(client, f"/registry?edit={edit}")
    assert [field["value"] for field in form.select("#edit-value")] == [opened]

    answer = send(client, form, "Save", value="30")

    assert answer.status_code == 303
    assert limit(client, name)[0] == shown
    says = f"Saved the change to {name[0].lower()}{name[1:]}."
    assert words(page(client, answer.headers["location"]), ".notice") == [says]


@pytest.mark.parametrize("typed", ["", "0", "ten", "1000001", "99999999", "²", "-1"])
def test_a_limit_that_is_no_number_is_refused_and_kept_in_the_form(site: Site, client: TestClient, typed: str):
    answer = send(client, page(client, "/registry?edit=publishes"), "Save", value=typed)

    assert alert_of(answer) == (400, "Type a whole number from 1 to 1000000.")
    assert [field["value"] for field in soup(answer.text).select("#edit-value")] == [typed]
    assert show_limits(site.store, site.as_role(Role.ADMINISTRATOR)).publishes_per_hour == 20


def test_limits_changed_since_the_page_was_read_are_kept(site: Site, client: TestClient):
    form = page(client, "/registry?edit=space")
    set_limits(site.store, site.as_role(Role.ADMINISTRATOR), LimitsChange(quota_bytes=20_000_000_000))

    answer = send(client, form, "Save", value="30")

    assert alert_of(answer)[0] == 409
    assert limit(client, "Space for packages")[0] == "20 GB"


def test_a_limit_the_page_has_not_is_not_found(client: TestClient):
    form = form_of(page(client, "/registry?edit=space"), "Save")
    sent = {str(field["name"]): str(field["value"]) for field in form.select("input")}

    assert client.post("/registry/limits/other", data=sent).status_code == 404


# -- whose it is -----------------------------------------------------------------------------------


def test_an_operator_is_refused_every_page_and_form(site: Site):
    path = listed(site)
    with signed_in(site, "olive") as olive:
        [token] = page(olive, "/runs").select("header form[method=post] input[type=hidden]")
        sent = {str(token["name"]): str(token["value"]), "version": "1", "value": "1", "url": TEAM}
        got = [olive.get(each).status_code for each in ("/registry", path)]
        posted = [
            olive.post(each, data=sent).status_code for each in ("/registry/indexes", path, "/registry/limits/space")
        ]

    assert (got, posted) == ([403, 403], [403, 403, 403])
    assert len(site.audited("fcon.tenant")) >= 5
    assert [each[1] for each in site.audited("fcon.package_index")] == ["insert"]


def test_a_user_name_that_holds_html_is_only_text(site: Site, client: TestClient):
    add_index(site.store, site.as_role(Role.ADMINISTRATOR), NewIndex(TEAM, "<b>ci</b>"), None)

    text = client.get("/registry").text

    assert "&lt;b&gt;ci&lt;/b&gt;" in text and "<b>ci" not in text
