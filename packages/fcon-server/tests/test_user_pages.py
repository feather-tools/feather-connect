"""The Users pages through the whole app, signed in (dashboard-pages, issue 176; design decisions 8 and 10).

An administrator adds a user with a password that works once, gives a role, gives and takes back
the two rights besides it, disables and enables, and resets a lost password; refused below an
administrator, for a change made since the page was read, and for the last administrator. A password is
never put back.
"""

from collections.abc import Iterator

import pytest
from administration_kit import elsewhere, send
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from pages_kit import PASSWORD, Site, a_site, alert_of, fact, form_of, page, row, signed_in, soup, words

from fcon_server.store.clock import SystemClock
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.managing import PAGE, disable_user, list_users, set_role, show_user
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

FIRST = "ben-first-password-1"
OLIVE = "/users/olive"
CHANGED = "Someone else changed the user olive since it was read: here it is as it is now."
DOUBLE = {"password": FIRST, "password_again": FIRST}
RESET = "olive-reset-password-1"
RESETS = {"password": RESET, "password_again": RESET}


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """ann, an administrator, signed in."""
    with signed_in(site, "ann") as client:
        yield client


def form_of_sign_in(client: TestClient) -> Tag:
    """The field of the sign-in page a browser sends back."""
    field = soup(client.get("/sign-in").text).select_one("input[name=sign_in_token]")
    assert field is not None
    return field


def right_button(shown: BeautifulSoup, right: str) -> str:
    """The button in the row of the right."""
    return row(shown, next(name for name in words(shown, "tbody tr th") if name.startswith(right)))[2]


# -- the users ---------------------------------------------------------------------------------


def test_the_users_show_their_role_rights_state_and_when_they_were_seen(client: TestClient):
    shown = page(client, "/users")

    ann, vera = row(shown, "ann"), row(shown, "vera")
    assert ann[1:5] == ["administrator", "no", "no", "active"]
    assert (ann[5].endswith("UTC"), ann[6].endswith("UTC"), vera[6]) == (True, True, "never")
    assert words(shown, ".tabs [aria-current=page]") == ["Users"]
    assert words(shown, ".sidebar [aria-current=page]") == ["Users"]
    assert words(page(client, "/users/vera"), ".sidebar [aria-current=page]") == ["Users"]
    assert [link["href"] for link in shown.select("tbody th a")] == ["/users/ann", OLIVE, "/users/vera"]


def test_the_users_are_paged_by_name(site: Site, client: TestClient):
    for number in range(PAGE):
        add_user(site.store, site.as_role(Role.ADMINISTRATOR), NewUser(f"b{number:02}", PASSWORD))

    first = page(client, "/users")
    second = page(client, str(first.select(".paging a")[0]["href"]))

    assert (len(first.select("tbody tr")), words(second, "tbody th")) == (PAGE, ["b24", "olive", "vera"])
    assert words(second, ".paging a") == ["First users"]


@pytest.mark.parametrize("path", ["/users", "/users?add=yes", OLIVE])
def test_an_operator_is_refused_the_pages_and_it_is_audited(site: Site, client: TestClient, path: str):
    with signed_in(site, "olive") as olive:
        assert olive.get(path).status_code == 403

    assert [each[1] for each in site.audited("fcon.tenant")][-1] == "refused"


@pytest.mark.parametrize(
    ("path", "sent"),
    [
        ("/users", {"name": "ben", "role": "administrator", **DOUBLE}),
        ("/users/vera/role", {"role": "administrator", "version": "1"}),
        ("/users/vera/rights", {"right": "holds", "to": "yes", "version": "1"}),
        ("/users/vera/state", {"to": "disabled", "version": "1"}),
        ("/users/vera/password", {**RESETS, "version": "1"}),
    ],
)
def test_an_operator_s_form_is_refused(site: Site, client: TestClient, path: str, sent: dict[str, str]):
    with signed_in(site, "olive") as olive:
        [token] = page(olive, "/runs").select("header form[method=post] input[type=hidden]")
        answer = olive.post(path, data=sent | {str(token["name"]): str(token["value"])})

    assert answer.status_code == 403
    assert site.audited("fcon.tenant")[-1][1] == "refused"


# -- adding one ------------------------------------------------------------------------------


def test_a_user_added_must_choose_their_own_password(site: Site, client: TestClient):
    shown = page(client, "/users?add=yes")

    answer = send(client, shown, "Add user", name="Ben@Example.com", role="operator", holds="yes", **DOUBLE)

    assert (answer.status_code, answer.headers["location"]) == (303, "/users/ben%40example.com?changed=added")
    ben = page(client, answer.headers["location"])
    assert words(ben, ".notice") == ["ben@example.com is added, an operator. Their password works for one sign-in."]
    assert (fact(ben, "Role"), fact(ben, "Approves held deliveries"), fact(ben, "Sees personal data")) == (
        "operator",
        "yes",
        "no",
    )
    assert fact(ben, "Added").endswith("by ann")
    client.cookies.clear()
    token = str(form_of_sign_in(client)["value"])
    signs_in = client.post("/sign-in", data={"username": "ben@example.com", "password": FIRST, "sign_in_token": token})
    assert signs_in.status_code == 303
    assert client.get("/").headers["location"] == "/choose-password"
    kept = show_user(site.store, site.as_role(Role.ADMINISTRATOR), "ben@example.com")
    assert (kept.may_decide_holds, kept.may_see_personal_data) == (True, False)


@pytest.mark.parametrize(
    ("typed", "refusal"),
    [
        ({"name": "ben", "password": FIRST, "password_again": "another-one-1"}, (400, "The two entries are not the")),
        ({"name": "ben", "password": "short", "password_again": "short"}, (400, "The password is too short")),
        ({"name": "Ben Smith", **DOUBLE}, (400, "A name is 1 to 64 lowercase letters")),
        ({"name": "olive", **DOUBLE}, (409, "The user name 'olive' is taken.")),
    ],
    ids=["different", "short", "name", "taken"],
)
def test_a_user_refused_leaves_the_form_open_without_the_password(
    client: TestClient, typed: dict[str, str], refusal: tuple[int, str]
):
    answer = send(client, page(client, "/users?add=yes"), "Add user", role="operator", personal_data="yes", **typed)

    status, alert = alert_of(answer)
    assert (status, alert.startswith(refusal[1])) == (refusal[0], True), alert
    form = form_of(soup(answer.text), "Add user")
    named = {str(field["name"]): field.get("value") for field in form.select("input")}
    assert (named["name"], named["password"], named["password_again"]) == (typed["name"], None, None)
    assert [option["value"] for option in form.select("option[selected]")] == ["operator"]
    assert [box["name"] for box in form.select("input[checked]")] == ["personal_data"]
    assert FIRST not in answer.text


def test_a_name_no_field_can_send_is_refused(client: TestClient):
    answer = send(client, page(client, "/users?add=yes"), "Add user", name="ben\x00", **DOUBLE)

    assert answer.status_code == 400


# -- a user ------------------------------------------------------------------------------------


def test_a_role_changed_is_said_and_shown(client: TestClient):
    answer = send(client, page(client, OLIVE), "Change role", role="administrator")

    assert (answer.status_code, answer.headers["location"]) == (303, f"{OLIVE}?changed=role")
    shown = page(client, answer.headers["location"])
    assert words(shown, ".notice") == ["olive is now an administrator, from their next page."]
    assert fact(shown, "Role") == "administrator"


def test_the_roles_offered_are_the_three(client: TestClient):
    roles = ["viewer", "operator", "administrator"]

    assert words(page(client, "/users?add=yes"), "#user-role option") == roles
    assert words(page(client, OLIVE), "#role option") == roles


RETIRED = "The developer role is retired: give the operator role instead."


@pytest.mark.parametrize(
    ("role", "refusal"),
    [("developer", RETIRED), ("king", "Choose one of the roles in the list.")],
    ids=["retired", "none"],
)
def test_a_role_no_list_offers_is_refused(site: Site, client: TestClient, role: str, refusal: str):
    adding = send(client, page(client, "/users?add=yes"), "Add user", name="dee", role=role, **DOUBLE)
    changing = send(client, page(client, OLIVE), "Change role", role=role)

    assert (alert_of(adding), alert_of(changing)) == ((400, refusal), (400, refusal))
    kept = {user.name: user.role for user in list_users(site.store, site.as_role(Role.ADMINISTRATOR))}
    assert kept == {"ann": Role.ADMINISTRATOR, "olive": Role.OPERATOR, "vera": Role.VIEWER}


@pytest.mark.parametrize(
    ("right", "named"),
    [
        ("Approves held deliveries", "the right to approve held deliveries"),
        ("Sees personal data", "the right to see personal data"),
    ],
)
def test_a_right_is_given_and_taken_back(client: TestClient, right: str, named: str):
    seen = [fact(page(client, OLIVE), right)]
    for button in ("Give", "Take back"):
        shown = page(client, OLIVE)
        assert right_button(shown, right) == f"{button} {named}"
        answer = send(client, shown, f"{button} {named}")
        shown = page(client, answer.headers["location"])
        assert words(shown, ".notice") == ["The change holds from their next page."]
        seen.append(fact(shown, right))

    assert seen == ["no", "yes", "no"]


def test_one_who_lacks_only_the_right_to_approve_is_told_so(client: TestClient):
    answer = client.get("/holds")

    assert answer.status_code == 403
    assert "needs the right to approve held deliveries" in answer.text
    assert "Your role does not allow" not in answer.text


def test_a_viewer_s_right_to_approve_says_when_it_counts(client: TestClient):
    counts = "It counts once they are an operator or above."

    assert counts in " ".join(words(page(client, "/users/vera"), ".detail"))
    assert counts not in " ".join(words(page(client, OLIVE), ".detail"))


def test_a_disabled_user_is_signed_out_and_can_be_let_in_again(site: Site, client: TestClient):
    with signed_in(site, "olive") as olive:
        answer = send(client, page(client, OLIVE), "Disable olive")
        assert olive.get("/").status_code == 303

    shown = page(client, answer.headers["location"])
    assert (words(shown, ".notice"), fact(shown, "State")) == (["olive is disabled."], "disabled")
    shown = page(client, send(client, shown, "Enable olive").headers["location"])
    assert (words(shown, ".notice"), fact(shown, "State")) == (["olive is active."], "active")


def test_a_change_made_since_the_page_was_read_is_kept(site: Site, client: TestClient):
    shown = page(client, OLIVE)
    set_role(site.store, site.as_role(Role.ADMINISTRATOR), "olive", Role.VIEWER)

    answer = send(client, shown, "Change role", role="administrator")

    assert alert_of(answer) == (409, CHANGED)
    assert fact(soup(answer.text), "Role") == "viewer"


def test_a_form_pressed_twice_changes_it_once(site: Site, client: TestClient):
    shown = page(client, OLIVE)

    answers = [send(client, shown, "Change role", role="viewer").status_code for _ in range(2)]

    assert answers == [303, 303]
    assert [each[1] for each in site.audited("fcon.user") if str(each[0]).startswith("user:")] == ["update"]


@pytest.mark.parametrize(("button", "typed"), [("Change role", {"role": "viewer"}), ("Disable ann", {})])
def test_the_last_administrator_stays_one(client: TestClient, button: str, typed: dict[str, str]):
    answer = send(client, page(client, "/users/ann"), button, **typed)

    assert alert_of(answer) == (409, "ann is the only administrator; make another one first.")


def test_a_user_leads_to_what_they_did(client: TestClient):
    [did] = page(client, "/users/ann").select(".facts a")

    assert did["href"] == "/audit?name=ann"


def test_a_user_the_tenant_has_not_is_not_found(site: Site, client: TestClient):
    add_user(site.store, elsewhere(site), NewUser("zed", PASSWORD))

    assert {client.get(f"/users/{name}").status_code for name in ("nobody", "zed", "%00", "x" * 201)} == {404}


def test_a_change_of_a_user_the_tenant_has_not_is_not_found(client: TestClient):
    form = form_of(page(client, OLIVE), "Change role")
    sent = {str(field["name"]): str(field["value"]) for field in form.select("input")}

    for name in ("nobody", "%00"):
        assert client.post(f"/users/{name}/role", data=sent | {"role": "viewer"}).status_code == 404


def test_a_role_that_is_none_is_refused_on_the_page(client: TestClient):
    added = send(client, page(client, "/users?add=yes"), "Add user", name="ben", role="king", **DOUBLE)
    changed = send(client, page(client, OLIVE), "Change role", role="king")

    assert alert_of(added) == alert_of(changed) == (400, "Choose one of the roles in the list.")
    assert form_of(soup(added.text), "Add user").select("input[value=ben]")


def test_a_name_that_holds_html_is_only_text(site: Site, client: TestClient):
    """A user name can't hold any, a display name may."""
    add_user(site.store, site.as_role(Role.ADMINISTRATOR), NewUser("cat", PASSWORD, display_name="<b>Cat</b>"))

    for path in ("/users", "/users/cat"):
        answer = client.get(path)
        assert "&lt;b&gt;Cat&lt;/b&gt;" in answer.text and "<b>Cat" not in answer.text


def test_a_disabled_user_shows_so_in_the_list(site: Site, client: TestClient):
    disable_user(site.store, SystemClock(), site.as_role(Role.ADMINISTRATOR), "vera")

    assert row(page(client, "/users"), "vera")[4] == "disabled"


# -- a lost password -----------------------------------------------------------------------------


def test_a_reset_signs_them_out_and_the_password_works_for_one_sign_in(site: Site, client: TestClient):
    with signed_in(site, "olive") as olive:
        answer = send(client, page(client, OLIVE), "Reset the password", **RESETS)
        assert olive.get("/").status_code == 303

    assert (answer.status_code, answer.headers["location"]) == (303, f"{OLIVE}?changed=password")
    said = (
        "olive's new password works for one sign-in; then they choose their own."
        " They are signed out everywhere; their API tokens still work."
    )
    assert words(page(client, answer.headers["location"]), ".notice") == [said]
    client.cookies.clear()
    token = str(form_of_sign_in(client)["value"])
    signs_in = client.post("/sign-in", data={"username": "olive", "password": RESET, "sign_in_token": token})
    assert signs_in.status_code == 303
    assert client.get("/").headers["location"] == "/choose-password"


@pytest.mark.parametrize(
    ("typed", "refusal"),
    [
        ({"password": RESET, "password_again": "another-one-1"}, "The two entries are not the"),
        ({"password": "q7zx", "password_again": "q7zx"}, "The password is too short"),
    ],
    ids=["different", "short"],
)
def test_a_reset_refused_says_why_and_puts_no_password_back(client: TestClient, typed: dict[str, str], refusal: str):
    answer = send(client, page(client, OLIVE), "Reset the password", **typed)

    status, alert = alert_of(answer)
    assert (status, alert.startswith(refusal)) == (400, True), alert
    assert typed["password"] not in answer.text


def test_a_reset_of_a_user_changed_since_the_page_was_read_is_refused(site: Site, client: TestClient):
    shown = page(client, OLIVE)
    set_role(site.store, site.as_role(Role.ADMINISTRATOR), "olive", Role.VIEWER)

    assert alert_of(send(client, shown, "Reset the password", **RESETS)) == (409, CHANGED)
