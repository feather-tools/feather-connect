"""A connection's page where an operator chooses how each side signs in, through the whole app (spec: sign-in-choice; the checklist on #210).

A card for each side, one form that opens in its place with every kind's fields, one Save; a
refused one opens the form again with what was typed, except secrets. "shop-flows 1.0" reads and
writes through "shop-api" in the pages' own tenant of a database of the test's own.
"""

import re
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from choice_kit import (
    ADDRESS,
    CLIENT_SECRET,
    NEWER_CHOICE,
    OTHER_ADDRESS,
    SHOP_API,
    SHOP_KEY,
    SHOP_PASSWORD,
    TOKEN_ADDRESS,
    NewerSettings,
    PagedSettings,
    shop_api,
)
from connections_kit import KEY_TEXT, recorder
from fastapi.testclient import TestClient
from httpx2 import Response

from fcon_server.app import create_app
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant
from fcon_server.worker.heartbeats import Hosted, start_worker

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"
PAGE = f"/connections/{SHOP_API}"
READ_FORM, READ_POST = f"{PAGE}?sign_in=read", f"{PAGE}/sign-in/read"
BY_KEY = {"kind": "api_key", "base_url": ADDRESS, "api_key.header": "X-Api-Key", "api_key.api-key": SHOP_KEY}


@dataclass(frozen=True)
class Site:
    """The test's database, with shop-flows recorded, an operator "olive" and a viewer "vera"."""

    url: str
    store: Store
    context: Context

    def operator(self) -> Caller:
        return Caller(Context(self.context.tenant_id, "user:olive", "test", reason="by command"), Role.OPERATOR)

    def sets(self, name: str, value: str) -> None:
        set_setting(self.store, self.operator(), Target(SHOP_API, name), value)

    def seals(self, name: str, value: str) -> None:
        set_secret(self.store, self.operator(), Target(SHOP_API, name), value, key=EncryptionKey(KEY_TEXT))


@pytest.fixture
def site(empty_database_url: str) -> Site:
    upgrade(empty_database_url, SystemClock())
    store = Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    admin = Caller(context, Role.ADMINISTRATOR)
    for name, role in (("ann", Role.ADMINISTRATOR), ("olive", Role.OPERATOR), ("vera", Role.VIEWER)):
        add_user(store, admin, NewUser(name, PASSWORD, role))
    with psycopg.connect(empty_database_url) as connection:
        connection.execute("UPDATE fcon.user SET must_choose_password = false")
    record(store, recorder(context), shop_api())
    return Site(empty_database_url, store, context)


@contextmanager
def signed_in(site: Site, name: str, *, allow_http: bool = False) -> Generator[TestClient]:
    key = EncryptionKey(KEY_TEXT)
    app = create_app(
        site.url, keys=KEYS, secure_cookies=False, pool_size=1, encryption_key=key, sign_in_allow_http=allow_http
    )
    with TestClient(app, follow_redirects=False) as client:
        token = soup(client.get("/sign-in").text).find("input", attrs={"name": "sign_in_token"})
        assert isinstance(token, Tag)
        client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": str(token["value"])})
        yield client


@pytest.fixture
def olive(site: Site) -> Iterator[TestClient]:
    with signed_in(site, "olive") as client:
        yield client


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def text(shown: BeautifulSoup | Tag, selector: str = "") -> str:
    found = shown.select_one(selector) if selector else shown
    assert found is not None, selector
    return " ".join(found.get_text(" ", strip=True).split())


def page(client: TestClient, path: str = PAGE) -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200, path
    return soup(answer.text)


def card(shown: BeautifulSoup, side: str) -> dict[str, str]:
    """A side's card: its badge, its link, what it says while nothing is chosen, and each of its lines."""
    [found] = shown.select(f'section.side[data-side="{side}"]')
    lines = {text(line, "dt"): text(line, "dd") for line in found.select("dl > div")}
    said = [text(each, "p") for each in [found] if each.select_one("p")]
    return {"badge": text(found, ".badge"), "link": text(found, "header a"), **lines, **dict.fromkeys(said, "")}


def hidden(form: Tag) -> dict[str, str]:
    return {str(each["name"]): str(each["value"]) for each in form.select("input[type=hidden]")}


def save(client: TestClient, fields: dict[str, str], side: str = "read", **more: str) -> Response:
    """Posts the side's open form with its hidden fields, as a browser does, the reason "first setup" unless told otherwise."""
    [form] = page(client, f"{PAGE}?sign_in={side}").select("form.sign-in-form")
    data = {**hidden(form), "reason": "first setup", **fields, **more}
    return client.post(str(form["action"]), data=data)


# -- the cards ----------------------------------------------------------------------------------------


def test_a_side_with_nothing_chosen_says_what_cannot_run(olive: TestClient):
    shown = page(olive)

    assert card(shown, "read") == {
        "badge": "Not chosen yet",
        "link": "Choose how the read side signs in",
        "shop-flows.orders can’t be read until you choose how this side signs in.": "",
    }
    waits = "shop-flows.prices-to-shop can’t deliver until you choose how this side signs in."
    assert waits in card(shown, "write")


def test_a_save_shows_the_side_ready_with_its_key_only_as_set(olive: TestClient):
    answer = save(olive, BY_KEY)
    shown = page(olive, answer.headers["location"])

    lines = card(shown, "read")
    assert (answer.status_code, text(shown, ".notice")) == (303, "Saved how the read side signs in.")
    assert (lines["badge"], lines["Signs in with"], lines["Address"], lines["Header"]) == (
        "Ready",
        "API key",
        ADDRESS,
        "X-Api-Key",
    )
    assert re.fullmatch(r"Set olive, \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC", lines["API key"])
    assert (card(shown, "write")["badge"], SHOP_KEY in str(shown)) == ("Not chosen yet", False)


def test_a_side_part_set_is_not_ready_and_says_what_is_not_set(site: Site, olive: TestClient):
    site.sets("read.sign_in", "password")
    site.sets("read.base_url", ADDRESS)

    lines = card(page(olive), "read")

    assert (lines["badge"], lines["User"], lines["Password"]) == ("Not ready", "Not set", "Not set")


def test_a_side_with_no_sign_in_shows_its_address_alone(site: Site, olive: TestClient):
    site.sets("read.sign_in", "none")
    site.sets("read.base_url", ADDRESS)

    lines = card(page(olive), "read")

    assert lines == {
        "badge": "Ready",
        "link": "Change how the read side signs in",
        "Signs in with": "No sign-in",
        "Address": ADDRESS,
    }


def signs_in_by_refresh_token(site: Site) -> None:
    values = {"sign_in": "refresh_token", "base_url": ADDRESS, "token_url": TOKEN_ADDRESS, "client_id": "feather"}
    for name, value in values.items():
        site.sets(f"read.{name}", value)
    site.seals("read.client-secret", CLIENT_SECRET)
    site.seals("read.refresh-token", "r3fr3sh-t0k3n")


def test_an_oauth2_side_says_where_its_sign_in_stands(site: Site, olive: TestClient):
    signs_in_by_refresh_token(site)

    lines = card(page(olive), "read")

    assert (lines["badge"], lines["State"], lines["Token address"]) == ("Ready", "not signed in yet", TOKEN_ADDRESS)
    assert (lines["Client id"], lines["Refresh token"].startswith("Set ")) == ("feather", True)


def test_a_scope_and_details_sent_another_way_than_usual_show_on_the_card(site: Site, olive: TestClient):
    signs_in_by_refresh_token(site)
    usual = card(page(olive), "read")

    site.sets("read.scope", "orders")
    site.sets("read.client_auth", "body")
    lines = card(page(olive), "read")

    assert [name for name in ("Scope", "Client details are sent") if name in usual] == []
    assert (lines["Scope"], lines["Client details are sent"]) == ("orders", "In the form")


def test_a_failed_sign_in_shows_on_its_card_with_when_and_why(site: Site, olive: TestClient):
    signs_in_by_refresh_token(site)
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.connection_token SET failed_at = now(), failure = 'invalid_client'")

    shown = page(olive)

    lines = card(shown, "read")
    assert (lines["badge"], text(shown, ".side dd.problem")) == ("Failed", lines["State"])
    assert re.fullmatch(r"sign-in failed at .* UTC: the client is not accepted", lines["State"])


def test_the_tables_leave_out_the_sign_ins_fields(olive: TestClient):
    assert page(olive).select("table") == []


def test_a_connections_own_settings_keep_their_table(site: Site, olive: TestClient):
    record(site.store, recorder(site.context), shop_api(PagedSettings, "2.0"))

    names = [text(each) for each in page(olive).select("table tbody th")]

    assert names == ["read.page_size", "write.page_size"]


def test_the_list_counts_only_what_the_chosen_kinds_need(site: Site, olive: TestClient):
    site.sets("read.sign_in", "api_key")
    site.sets("read.base_url", ADDRESS)

    cells = [text(cell) for cell in page(olive, "/connections").select("tbody td")]

    # The read side needs its kind, address and header, and its key; the write side only the choice.
    assert cells[1:3] == ["3 of 4 set", "0 of 1 set"]


def moves_past_the_edits(site: Site, base_url: str) -> None:
    """The read side at another address, its key kept: no edit leaves it so, which each clear the key."""
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.connection_setting SET value = %s WHERE setting = 'read.base_url'", (base_url,))


def test_a_side_whose_key_was_set_for_another_address_is_not_ready(site: Site, olive: TestClient):
    save(olive, BY_KEY)
    moves_past_the_edits(site, OTHER_ADDRESS)

    lines = card(page(olive), "read")

    assert (lines["badge"], lines["API key"]) == (
        "Not ready",
        "Set for another address The address changed since, so it must be set again.",
    )


def test_a_key_set_for_another_address_cannot_be_kept(site: Site, olive: TestClient):
    save(olive, BY_KEY)
    moves_past_the_edits(site, OTHER_ADDRESS)

    hint = text(page(olive, READ_FORM), "#api_key-api-key-hint")

    assert hint == "It was set for another address: type it again."


def test_a_kind_the_version_no_longer_offers_is_as_none_chosen(site: Site, olive: TestClient):
    site.sets("read.sign_in", "password")
    record(site.store, recorder(site.context), shop_api(NewerSettings, "2.0", NEWER_CHOICE))

    counted = [text(cell) for cell in page(olive, "/connections").select("tbody td")][1]

    assert (card(page(olive), "read")["badge"], counted) == ("Not chosen yet", "0 of 2 set")


# -- the form --------------------------------------------------------------------------------------------


def test_the_form_opens_in_its_sides_place_with_the_five_kinds(olive: TestClient):
    shown = page(olive, READ_FORM)

    kinds = [str(each["value"]) for each in shown.select("form.sign-in-form input[name=kind]")]
    assert (text(shown, ".side-form h3"), kinds) == (
        "How the read side signs in",
        ["none", "api_key", "password", "client_details", "refresh_token"],
    )
    assert [str(each["data-side"]) for each in shown.select("section.side")] == ["write"]
    assert shown.select("input[name=kind][checked]") == []


@pytest.mark.parametrize(
    ("kind", "labels"),
    [
        ("api_key", ["Header", "API key"]),
        ("password", ["User", "Password"]),
        (
            "client_details",
            ["Token address", "Client id", "Client secret", "Scope (optional)", "Client details are sent"],
        ),
        (
            "refresh_token",
            [
                "Token address",
                "Client id",
                "Client secret",
                "Refresh token",
                "Scope (optional)",
                "Client details are sent",
            ],
        ),
    ],
)
def test_each_kind_has_its_own_fields(olive: TestClient, kind: str, labels: list[str]):
    shown = page(olive, READ_FORM)

    assert [text(each) for each in shown.select(f"div.of-{kind} label")] == labels


def test_every_field_has_a_label_and_every_hint_is_its_fields(olive: TestClient):
    shown = page(olive, READ_FORM)
    form = shown.select_one("form.sign-in-form")
    assert form is not None

    fields = form.select(".field input, .field select")
    ids = [str(each["id"]) for each in fields]
    hints = [str(each["aria-describedby"]) for each in fields if each.get("aria-describedby")]
    assert [str(each["for"]) for each in form.select(".field label")] == ids
    assert (len(set(ids)), all(form.select_one(f"#{each}") for each in hints)) == (len(ids), True)


def test_the_form_opens_with_the_values_in_force_and_the_key_empty(olive: TestClient):
    save(olive, {**BY_KEY, "api_key.header": "X-Key"})

    shown = page(olive, READ_FORM)
    header, key = shown.select_one("#api_key-header"), shown.select_one("#api_key-api-key")
    assert header is not None and key is not None

    assert (header["value"], key.get("value"), key["type"]) == ("X-Key", None, "password")
    hint = text(shown, "#api_key-api-key-hint")
    assert hint.startswith("Set by olive, ") and hint.endswith("Leave empty to keep it; a new address needs it again.")
    assert [str(each["value"]) for each in shown.select("input[name=kind][checked]")] == ["api_key"]


def focused(shown: BeautifulSoup) -> list[str]:
    """The kinds the page puts the focus on as it opens."""
    return [str(each.get("value")) for each in shown.select("[autofocus]")]


def test_a_form_opens_with_the_focus_on_the_kind_chosen_or_the_first(olive: TestClient):
    unchosen = focused(page(olive, READ_FORM))
    save(olive, BY_KEY)

    assert (unchosen, focused(page(olive, READ_FORM))) == (["none"], ["api_key"])


def test_every_other_kind_says_what_saving_it_removes(olive: TestClient):
    save(olive, BY_KEY)

    shown = page(olive, READ_FORM)

    removes = {" ".join(each["class"]): text(each) for each in shown.select(".removes")}
    said = "Saving removes the API key kept for this side."
    kinds = ("none", "password", "client_details", "refresh_token")
    assert removes == {f"removes of of-{kind}": said for kind in kinds}


def test_a_connections_form_for_no_side_opens_none(olive: TestClient):
    assert page(olive, f"{PAGE}?sign_in=both").select("form.sign-in-form") == []


def test_a_page_whose_form_is_open_does_not_refresh_while_a_test_runs(site: Site, olive: TestClient):
    start_worker(site.store, site.context, "1.0", (Hosted("shop-flows", "1.0"),))
    with site.store.transaction(site.context) as tx:
        tx.insert(
            CONNECTION_TEST_REQUEST,
            {"connection": SHOP_API, "package": "shop-flows", "version": "1.0", "state": "queued"},
        )

    refreshed = [bool(page(olive, path).select("meta[http-equiv=refresh]")) for path in (PAGE, READ_FORM)]

    assert refreshed == [True, False]


# -- a Save ------------------------------------------------------------------------------------------------


def test_only_the_header_changes_and_the_key_is_kept(olive: TestClient):
    save(olive, BY_KEY)

    answer = save(olive, {**BY_KEY, "api_key.header": "X-Key", "api_key.api-key": ""})

    lines = card(page(olive), "read")
    assert (answer.status_code, lines["Header"], lines["API key"].startswith("Set ")) == (303, "X-Key", True)


def refused(answer: Response, status_code: int = 400) -> tuple[str, BeautifulSoup]:
    """A refused Save's text, and the page it is on."""
    assert answer.status_code == status_code
    shown = soup(answer.text)
    return text(shown, ".side-form .alert"), shown


def test_a_refused_save_keeps_the_form_open_with_what_was_typed_but_the_secret(olive: TestClient):
    typed = {"kind": "password", "base_url": "http://api.shop.example/v3", "password.user": "feather"}

    said, shown = refused(save(olive, {**typed, "password.password": SHOP_PASSWORD}, reason="moved"))

    assert said == "The address must start with https, because this side signs in there. Nothing was saved."
    opened = {str(each["name"]): each.get("value") for each in shown.select(".field input")}
    kept = {name: opened[name] for name in ("base_url", "password.user", "reason", "password.password")}
    assert kept == {
        "base_url": "http://api.shop.example/v3",
        "password.user": "feather",
        "reason": "moved",
        "password.password": None,
    }
    assert [str(each["value"]) for each in shown.select("input[name=kind][checked]")] == ["password"]
    assert (SHOP_PASSWORD in str(shown), shown.select(".alert[role=alert]") != []) == (False, True)


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"api_key.header": "", "api_key.api-key": ""}, "Give the API key."),
        ({"reason": ""}, "Every change to a connection needs a reason."),
        ({"kind": ""}, "Choose how this side signs in."),
    ],
)
def test_a_save_that_lacks_something_says_what_to_give(olive: TestClient, fields: dict[str, str], said: str):
    assert refused(save(olive, {**BY_KEY, **fields}))[0] == f"{said} Nothing was saved."


def test_a_new_address_without_the_key_is_refused_and_the_old_one_kept(olive: TestClient):
    save(olive, BY_KEY)

    said, _ = refused(save(olive, {**BY_KEY, "base_url": OTHER_ADDRESS, "api_key.api-key": ""}))

    assert said == "A new address needs the API key again. Nothing was saved."
    assert card(page(olive), "read")["Address"] == ADDRESS


def test_how_client_details_are_sent_stays_chosen_after_a_refused_save(olive: TestClient):
    typed = {"kind": "client_details", "base_url": ADDRESS, "client_details.client_auth": "body"}

    _, shown = refused(save(olive, typed))

    chosen = shown.select_one("#client_details-client_auth option[selected]")
    assert chosen is not None and text(chosen) == "In the form"


def test_a_side_changed_meanwhile_is_refused_and_shown_as_it_is_now(site: Site, olive: TestClient):
    [form] = page(olive, READ_FORM).select("form.sign-in-form")
    site.sets("read.sign_in", "none")
    site.sets("read.base_url", OTHER_ADDRESS)

    answer = olive.post(READ_POST, data={**hidden(form), **BY_KEY, "reason": "first setup"})

    said, shown = refused(answer, 409)
    assert said == (
        "Someone else changed how the read side signs in since you opened it. "
        "It is shown as it is now: check it, then save again."
    )
    assert card(shown, "read")["Address"] == OTHER_ADDRESS
    [again] = shown.select("form.sign-in-form")
    assert olive.post(READ_POST, data={**hidden(again), **BY_KEY, "reason": "mine"}).status_code == 303


def test_a_server_set_up_for_development_takes_a_plain_http_address(site: Site):
    with signed_in(site, "olive", allow_http=True) as client:
        assert save(client, {**BY_KEY, "base_url": "http://127.0.0.1:8000"}).status_code == 303


def token(client: TestClient) -> dict[str, str]:
    """The form token of the client's session, which every form carries."""
    form = page(client, "/connections" if client.get(PAGE).status_code != 200 else PAGE).select_one("form[method=post]")
    assert form is not None
    return {name: value for name, value in hidden(form).items() if name != "version"}


@pytest.mark.parametrize(
    ("path", "fields", "status_code"),
    [
        (f"{PAGE}/sign-in/both", BY_KEY, 404),
        ("/connections/nowhere/sign-in/read", BY_KEY, 404),
        (READ_POST, {**BY_KEY, "version.header": "x"}, 400),
        (READ_POST, {**BY_KEY, "api_key.header": "a\0b"}, 400),
    ],
)
def test_a_form_no_page_sends_is_refused(olive: TestClient, path: str, fields: dict[str, str], status_code: int):
    assert olive.post(path, data={**token(olive), **fields, "reason": "x"}).status_code == status_code


def test_a_viewer_may_not_save(site: Site):
    with signed_in(site, "vera") as client:
        shown = soup(client.get("/").text).select_one("form[method=post]")
        assert shown is not None

        assert client.post(READ_POST, data={**hidden(shown), **BY_KEY, "reason": "x"}).status_code == 403


def test_a_form_without_its_token_is_refused(olive: TestClient):
    assert olive.post(READ_POST, data={**BY_KEY, "reason": "x"}).status_code == 403
