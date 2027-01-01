"""The API tokens page through the whole app, signed in (dashboard-pages, issue 176; design decisions 13 and 14).

A token is made and shown once, in the answer to its form; the list never shows one, but when it was
last used; revoking is confirmed first. Refused below an administrator.
"""

import re
from collections.abc import Iterator
from datetime import timedelta

import pytest
from administration_kit import elsewhere, send
from fastapi.testclient import TestClient
from pages_kit import PASSWORD, Site, a_site, alert_of, form_of, page, row, signed_in, soup, words

from fcon_server.store.clock import FixedClock, SystemClock
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.managing import disable_user
from fcon_server.users.rights import Role
from fcon_server.users.tokens import PAGE, NewToken, make_token, revoke_token, token_caller

pytestmark = pytest.mark.database

ADD = "/tokens?add=yes"


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """ann, an administrator, signed in."""
    with signed_in(site, "ann") as client:
        yield client


def made(site: Site, name: str = "ci", user: str = "olive") -> str:
    """A token made for `user`: its text."""
    return make_token(site.store, site.as_role(Role.ADMINISTRATOR), NewToken(name, user, Role.OPERATOR)).token


def test_a_token_made_is_shown_once_and_works(site: Site, client: TestClient):
    shown = page(client, ADD)

    answer = send(client, shown, "Make token", name="ci", user="olive", role="operator", days="30")

    assert (answer.status_code, answer.headers["cache-control"]) == (200, "no-store")
    [token] = words(soup(answer.text), ".new-token code")
    assert re.fullmatch(r"fcon_[A-Za-z0-9_-]{43}", token)
    assert "Copy it now: it is not shown again." in words(soup(answer.text), ".notice")[0]
    listed = client.get("/tokens").text
    assert token not in listed
    assert row(soup(listed), "ci")[1:4] == ["olive", "operator", "all its role may"]
    caller = token_caller(site.store, site.context, token)
    assert caller is not None and caller.role == Role.OPERATOR


def test_with_no_token_the_page_says_so(client: TestClient):
    shown = page(client, "/tokens")

    assert "No API token yet." in words(shown, "main p")
    assert words(shown, ".tabs [aria-current=page]") == ["API tokens"]


def test_what_a_token_may_is_as_ticked(site: Site, client: TestClient):
    for name, ticked in (("both", {"holds": "yes", "personal_data": "yes"}), ("publish", {"publish": "yes"})):
        assert send(client, page(client, ADD), "Make token", name=name, user="olive", role="operator", **ticked)

    shown = page(client, "/tokens")
    assert [row(shown, name)[3] for name in ("both", "publish")] == [
        "all its role may, personal data, approvals",
        "publish packages only",
    ]


def test_the_list_says_when_a_token_was_last_used(site: Site, client: TestClient):
    token = made(site)
    before = row(page(client, "/tokens"), "ci")[5]

    token_caller(site.store, site.context, token)

    assert before == "never"
    assert row(page(client, "/tokens"), "ci")[5].endswith("UTC")


@pytest.mark.parametrize(
    ("typed", "refusal"),
    [
        ({"name": "CI", "user": "olive"}, (400, "A token's name is 1 to 64 lowercase letters")),
        ({"name": "ci", "user": "olive", "days": "soon"}, (400, "Type for how many days it works")),
        ({"name": "ci", "user": "olive", "days": "9999"}, (400, "A token lasts from 1 to 365 days, not 9999.")),
        ({"name": "ci", "user": "nobody"}, (400, "Choose the person the token acts as.")),
        ({"name": "ci", "user": "vera", "publish": "yes"}, (400, "The token ci would be a viewer's: a token that may")),
        ({"name": "ci", "user": "olive", "role": "administrator"}, (400, "A token is a viewer's")),
        ({"name": "ci", "user": "olive", "role": "king"}, (400, "Choose one of the roles in the list.")),
        ({"name": "taken", "user": "olive"}, (409, "A token is named taken already.")),
    ],
    ids=["name", "days", "too-long", "user", "publish", "administrator", "role", "taken"],
)
def test_a_token_refused_leaves_the_form_open(
    site: Site, client: TestClient, typed: dict[str, str], refusal: tuple[int, str]
):
    made(site, "taken")

    answer = send(client, page(client, ADD), "Make token", **typed)

    status, alert = alert_of(answer)
    assert (status, alert.startswith(refusal[1])) == (refusal[0], True), alert
    form = form_of(soup(answer.text), "Make token")
    assert [field["value"] for field in form.select("input[name=name]")] == [typed["name"]]


def test_a_disabled_user_is_not_offered(site: Site, client: TestClient):
    shown = page(client, ADD)
    disable_user(site.store, SystemClock(), site.as_role(Role.ADMINISTRATOR), "vera")

    assert words(page(client, ADD), "#token-user option") == ["ann", "olive"]
    assert alert_of(send(client, shown, "Make token", name="ci", user="vera")) == (409, "The user vera is disabled.")


def test_a_revoke_is_confirmed_first_and_then_final(site: Site, client: TestClient):
    token = made(site)
    [link] = page(client, "/tokens").select("tbody a[href$=revoke]")
    confirm = page(client, str(link["href"]))
    for shown in (page(client, "/tokens"), confirm):
        assert words(shown, ".sidebar [aria-current=page]") == ["API tokens"]
    assert words(confirm, "main > p") == [
        "Whatever uses the token ci stops working at once. This can't be undone.",
        "It was never used.",
    ]
    assert token_caller(site.store, site.context, token) is not None
    assert "It was last used at" in words(page(client, "/tokens/ci/revoke"), "main > p")[1]

    answers = [send(client, confirm, "Revoke") for _ in range(2)]

    assert [(answer.status_code, answer.headers["location"]) for answer in answers] == [(303, "/tokens?revoked=ci")] * 2
    shown = page(client, "/tokens?revoked=ci")
    assert words(shown, ".notice") == ["The token ci is revoked: it no longer works."]
    assert (row(shown, "ci")[7], shown.select("tbody a[href$=revoke]")) == ("revoked", [])
    assert token_caller(site.store, site.context, token) is None
    assert words(page(client, "/tokens/ci/revoke"), "main > p") == ["The token ci is revoked: it no longer works."]
    assert [each[1] for each in site.audited("fcon.api_token")] == ["insert", "update", "update"]


def test_the_address_alone_says_no_token_is_revoked(site: Site, client: TestClient):
    made(site)

    assert [words(page(client, f"/tokens?revoked={name}"), ".notice") for name in ("ci", "other")] == [[], []]


def test_the_tokens_are_paged_by_name(site: Site, client: TestClient):
    for number in range(PAGE + 1):
        made(site, f"ci-{number:02}")

    first = page(client, "/tokens")
    second = page(client, str(first.select(".paging a")[0]["href"]))

    assert (len(first.select("tbody tr")), words(second, "tbody th")) == (PAGE, ["ci-25"])
    assert words(second, ".paging a") == ["First tokens"]


def test_an_expired_token_shows_so(site: Site, client: TestClient):
    two_days_ago = FixedClock(SystemClock().now() - timedelta(days=2))
    upgrade(site.url, two_days_ago)  # on the first days of a month, the audit log needs the month before too
    long_ago = Store(OneConnectionEach(site.url, "t"), two_days_ago, new_id)
    make_token(long_ago, site.as_role(Role.ADMINISTRATOR), NewToken("old", "olive", Role.VIEWER, expires_in_days=1))

    assert row(page(client, "/tokens"), "old")[7:] == ["expired", ""]


@pytest.mark.parametrize("path", ["/tokens", ADD, "/tokens/ci/revoke"])
def test_an_operator_is_refused_the_pages_and_it_is_audited(site: Site, path: str):
    made(site)
    with signed_in(site, "olive") as olive:
        assert olive.get(path).status_code == 403
        [token] = page(olive, "/runs").select("header form[method=post] input[type=hidden]")
        sent = {str(token["name"]): str(token["value"]), "name": "x", "role": "viewer", "days": "1", "user": "olive"}
        assert olive.post(path.partition("?")[0], data=sent).status_code == 403

    assert [each[1] for each in site.audited("fcon.tenant")][-2:] == ["refused", "refused"]
    assert [each[1] for each in site.audited("fcon.api_token")] == ["insert"]


def test_a_token_the_tenant_has_not_is_not_found(site: Site, client: TestClient):
    other = elsewhere(site)
    add_user(site.store, other, NewUser("zed", PASSWORD))
    make_token(site.store, other, NewToken("theirs", "zed", Role.VIEWER))
    confirm = page_with_a_form(client)

    for name in ("theirs", "%00"):
        assert client.get(f"/tokens/{name}/revoke").status_code == 404
        assert client.post(f"/tokens/{name}/revoke", data=confirm).status_code == 404
    revoke_token(site.store, other, "theirs")  # still theirs to revoke


def page_with_a_form(client: TestClient) -> dict[str, str]:
    """The hidden field every form sends."""
    [token] = page(client, "/tokens").select("header form[method=post] input[type=hidden]")
    return {str(token["name"]): str(token["value"])}
