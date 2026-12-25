"""The Packages pages through the whole app, signed in (packages-flows-workers-pages, design decisions 1 to 5).

The packages and a package's versions for an operator, refused for a viewer; Install, the
confirmation of a switch, Try again and Cancel answered with a redirect to the package's page, or
with the refusal's text; nothing done twice for a second press, and nothing of another person's
overwritten. No worker runs here, so an install and a switch wait for one.
"""

from collections.abc import Iterator
from threading import BoundedSemaphore

import psycopg
import pytest
from fastapi.testclient import TestClient
from install_kit import a_version, answered, requests_of
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, words
from starlette.types import Message, Receive, Scope, Send
from switch_kit import STOCK, WAITING, definitions_of, installed, operator, state_of, switch_on_flow, switched_on

import fcon_sdk as fc
from fcon_server import package_pages, package_views
from fcon_server.registry import package_versions
from fcon_server.registry.going_live import count_failed_start
from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.registry.removing import withdraw
from fcon_server.registry.switching import switch
from fcon_server.store.errors import StoreError
from fcon_server.store.tables import PACKAGE_STATE
from fcon_server.worker.heartbeats import start_worker

pytestmark = pytest.mark.database

PACKAGE = "/packages/shop-flows"
CONFIRM = f"{PACKAGE}/versions/1.3/switch"
CHANGED = "Someone else changed the package since it was read: here it is as it is now."


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """shop-flows 1.2 switched on, and 1.3 installed."""
    site = a_site(empty_database_url)
    installed(site.store, site.context, "1.2")
    switched_on(site.store, site.context, "1.2")
    installed(site.store, site.context, "1.3")
    return site


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


def failed(site: Site, error: str = "no free host slot") -> None:
    """The switch to 1.3 asked for and marked failed, as workers mark it."""
    switch(site.store, operator(site.context), "shop-flows", "1.3")
    state = state_of(site.store, site.context)
    with site.store.transaction(site.context) as tx:
        values = {"state": "failed", "failed_starts": 10, "last_error": error}
        tx.update(PACKAGE_STATE, {"id": state.id}, values, state.row_version)


# -- the packages ------------------------------------------------------------------------------


def test_the_packages_show_what_is_on_and_their_state(site: Site, client: TestClient):
    a_version(site.store, site.context, "2.0", package="till-flows")
    failed(site, "its code <b>crashed</b> when it was imported:\nTraceback")

    shown = page(client, "/packages")

    assert row(shown, "shop-flows") == [
        "shop-flows",
        "1.2",
        "failed to switch to 1.3 its code <b>crashed</b> when it was imported:",
    ]
    assert row(shown, "till-flows") == ["till-flows", "none", ""]
    assert words(shown, ".sidebar [aria-current=page]") == ["Packages"]
    one = page(client, PACKAGE)
    assert "its code <b>crashed</b> when it was imported: Traceback." in words(one, ".switching p")[0]
    assert (shown.select("main b"), one.select("main b")) == ([], [])


def test_a_switched_on_version_withdrawn_since_is_flagged(site: Site, client: TestClient):
    withdraw(site.store, operator(site.context), "shop-flows", "1.2")

    assert row(page(client, "/packages"), "shop-flows")[2] == "running a withdrawn version"
    assert fact(page(client, PACKAGE), "Switched on") == "1.2 running a withdrawn version"


def test_with_no_package_the_page_says_so(empty_database_url: str):
    with signed_in(a_site(empty_database_url)) as client:
        [button, said] = words(page(client, "/packages"), "main p")

    assert (button, said) == (
        "Publish a package",
        "No package yet. Packages appear here once a version of one is published.",
    )


def test_a_long_error_is_cut_in_the_list():
    assert package_views.one_line("x" * 200) == "x" * 119 + "…"
    assert package_views.one_line("") == ""


def test_a_traceback_is_named_by_its_last_line_in_the_list():
    error = "Traceback (most recent call last):\n  File \"flows.py\", line 1\nKeyError: 'shop'\n"

    assert package_views.one_line(error) == "KeyError: 'shop'"


@pytest.mark.parametrize("path", ["/packages", PACKAGE, CONFIRM], ids=["list", "package", "confirmation"])
def test_a_viewer_is_refused_the_pages(site: Site, path: str):
    with signed_in(site, "vera") as viewer:
        answer = viewer.get(path)

    assert answer.status_code == 403
    assert "1.3" not in answer.text


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        (f"{PACKAGE}/versions/1.3/install", {}),
        (CONFIRM, {"version": "2"}),
        (f"{PACKAGE}/cancel-switch", {"version": "2", "target": "1.3"}),
    ],
    ids=["install", "switch", "cancel"],
)
def test_a_viewer_s_action_is_refused_and_audited(site: Site, path: str, fields: dict[str, str]):
    before = state_of(site.store, site.context)
    with signed_in(site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None

        answer = viewer.post(path, data={"csrf_token": str(token["value"]), **fields})

    assert answer.status_code == 403
    assert state_of(site.store, site.context) == before
    assert site.audited("fcon.tenant")[-1][1:] in [
        ("refused", "not allowed to install package versions"),
        ("refused", "not allowed to switch package versions"),
    ]


def test_an_action_without_the_form_s_token_is_refused(site: Site, client: TestClient):
    assert client.post(CONFIRM, data={"version": "2"}).status_code == 403
    assert state_of(site.store, site.context).state == "none"


# -- a package ---------------------------------------------------------------------------------


def test_a_package_lists_its_versions_newest_first_with_what_can_be_done(site: Site, client: TestClient):
    a_version(site.store, site.context, "1.4")

    shown = page(client, PACKAGE)

    lines = [
        [cell for index, cell in enumerate(row(shown, version)) if index not in (2,)]
        for version in words(shown, "tbody th")
    ]
    assert lines == [
        ["1.4", "published", "olive", "Install 1.4"],
        ["1.3", "installed", "olive", "Switch to 1.3"],
        ["1.2", "installed switched on", "olive", ""],
    ]
    assert (fact(shown, "Switched on"), fact(shown, "Switch")) == ("1.2", "none in progress")
    assert shown.select_one("meta[http-equiv=refresh]") is None


def test_older_versions_are_a_page_away(site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(package_versions, "PAGE", 1)
    newest = page(client, PACKAGE)
    [older] = newest.select(".paging a")

    shown = page(client, str(older["href"]))

    assert (words(newest, "tbody th"), words(shown, "tbody th")) == (["1.3"], ["1.2"])
    assert words(shown, ".paging a") == ["Newest versions"]


def test_a_package_never_switched_shows_none_on(site: Site, client: TestClient):
    a_version(site.store, site.context, "2.0", package="till-flows")

    shown = page(client, "/packages/till-flows")

    assert (fact(shown, "Switched on"), fact(shown, "Checksum")) == ("none", "–")


@pytest.mark.parametrize(
    "path",
    ["/packages/nobody", "/packages/shop-flows/versions/9.9/switch", "/packages/nobody/versions/1.3/switch"],
    ids=["package", "version", "package-to-switch"],
)
def test_what_is_not_published_is_not_found(client: TestClient, path: str):
    assert client.get(path).status_code == 404


# -- installing --------------------------------------------------------------------------------


def test_install_is_asked_for_once_and_the_page_updates_itself(
    site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    version_id = a_version(site.store, site.context, "1.4")
    start_worker(site.store, site.context, "1.0", ())

    def no_wait(*_: object) -> None:
        """No worker answers here, so the install's finish does not wait for one."""

    monkeypatch.setattr("fcon_server.package_pages.wait_for_install", no_wait)
    shown = page(client, PACKAGE)

    first, second = press(client, shown, "Install 1.4"), press(client, shown, "Install 1.4")

    assert [(each.status_code, each.headers["location"]) for each in (first, second)] == [(303, PACKAGE)] * 2
    assert len(requests_of(site.store, site.context, version_id)) == 1
    installing = page(client, PACKAGE)
    assert words(installing, ".notice") == ["Installing shop-flows 1.4. This page updates itself until it is done."]
    refresh = installing.select_one("meta[http-equiv=refresh]")
    assert refresh is not None and refresh["content"] == f"5; url={PACKAGE}?refreshed=1"
    assert row(installing, "1.4")[4] == ""


def test_an_install_with_no_worker_says_how_to_start_one_and_stops_refreshing(site: Site, client: TestClient):
    a_version(site.store, site.context, "1.4")
    press(client, page(client, PACKAGE), "Install 1.4")

    installing = page(client, PACKAGE)

    assert words(installing, ".notice") == [
        f"Installing shop-flows 1.4: waiting for a worker. {package_views.START_A_WORKER}"
    ]
    assert installing.select_one("meta[http-equiv=refresh]") is None


def test_an_install_is_finished_once_its_answer_is_sent(
    site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """The request finishes the install a worker answered, after the redirect."""
    version_id = a_version(site.store, site.context, "1.4")
    start_worker(site.store, site.context, "1.0", ())
    asked = install

    def asked_and_answered(*args: object) -> object:
        """The install asked for, and answered at once as a worker answers it."""
        shown = asked(*args)  # pyright: ignore[reportArgumentType]  # as the page calls it
        answered(site.store, site.context, version_id, answer=definitions_of("1.4"))
        return shown

    monkeypatch.setattr("fcon_server.package_pages.install", asked_and_answered)

    press(client, page(client, PACKAGE), "Install 1.4")

    assert row(page(client, PACKAGE), "1.4")[1] == "installed"


def test_an_install_s_answer_does_not_wait_for_the_worker(site: Site, monkeypatch: pytest.MonkeyPatch):
    a_version(site.store, site.context, "1.4")
    happened: list[str] = []

    def waited(*_: object) -> None:
        happened.append("waited")

    monkeypatch.setattr("fcon_server.package_pages.wait_for_install", waited)
    with signed_in(site) as client:
        shown = page(client, PACKAGE)
        app = client.app

        async def noting(scope: Scope, receive: Receive, send: Send) -> None:
            """The app, noting when an answer has been sent."""

            async def sent(message: Message) -> None:
                await send(message)
                if message["type"] == "http.response.body" and not message.get("more_body"):
                    happened.append("answered")

            await app(scope, receive, sent)

        with TestClient(noting, follow_redirects=False, cookies=client.cookies) as listened:
            press(listened, shown, "Install 1.4")

    assert happened == ["answered", "waited"]


def test_an_install_past_the_most_waited_for_is_left_to_the_sweeper(
    site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    a_version(site.store, site.context, "1.4")
    monkeypatch.setattr("fcon_server.package_pages._waiting", BoundedSemaphore(1))
    waited: list[str] = []

    def noted(*_: object) -> None:
        waited.append("waited")

    monkeypatch.setattr("fcon_server.package_pages.wait_for_install", noted)
    shown = page(client, PACKAGE)
    with package_pages._waiting:  # pyright: ignore[reportPrivateUsage]  # another install is waited for
        assert press(client, shown, "Install 1.4").status_code == 303

    assert (waited, row(page(client, PACKAGE), "1.4")[1]) == ([], "installing")


def test_an_install_the_database_stops_is_logged(
    site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    a_version(site.store, site.context, "1.4")

    def stopped(*_: object) -> None:
        raise StoreError

    monkeypatch.setattr("fcon_server.package_pages.wait_for_install", stopped)

    assert press(client, page(client, PACKAGE), "Install 1.4").status_code == 303
    assert "the install of shop-flows 1.4 was not waited for" in caplog.text


def test_an_install_among_older_versions_comes_back_to_them(
    site: Site, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(package_versions, "PAGE", 1)
    a_version(site.store, site.context, "1.4")
    a_version(site.store, site.context, "1.5")
    [older] = [str(each["href"]) for each in page(client, PACKAGE).select(".paging a")]
    shown = page(client, older)

    answer = press(client, shown, "Install 1.4")

    assert answer.headers["location"] == older
    assert row(page(client, older), "1.4")[1] == "installing"


def test_a_refused_install_says_why_and_what_to_do(site: Site, client: TestClient):
    version_id = a_version(site.store, site.context, "1.4")
    install(site.store, operator(site.context), InstallAsked("shop-flows", "1.4"))
    refusal = {
        "refused_check": "load",
        "refused_problem": "No module named 'shop_tools'",
        "refused_fix": "Fix the code.",
    }
    assert finish_install(site.store, site.context, answered(site.store, site.context, version_id, **refusal))

    line = row(page(client, PACKAGE), "1.4")

    assert line[1] == "refused Load check: No module named 'shop_tools'. Fix the code."
    assert line[4] == "Install again 1.4"


def test_an_install_of_a_version_withdrawn_since_is_refused(site: Site, client: TestClient):
    a_version(site.store, site.context, "1.4")
    shown = page(client, PACKAGE)
    withdraw(site.store, operator(site.context), "shop-flows", "1.4")

    assert alert_of(press(client, shown, "Install 1.4")) == (409, "shop-flows 1.4 is withdrawn.")


def test_an_install_of_a_version_not_published_is_not_found(site: Site, client: TestClient):
    a_version(site.store, site.context, "1.4")
    form = form_of(page(client, PACKAGE), "Install 1.4")
    token = form.select_one("input[name=csrf_token]")
    assert token is not None

    answer = client.post(f"{PACKAGE}/versions/9.9/install", data={"csrf_token": str(token["value"])})

    assert answer.status_code == 404


# -- switching ---------------------------------------------------------------------------------


def test_a_switch_is_confirmed_with_the_flows_it_changes(site: Site, client: TestClient):
    flows = [{"name": "shop-flows.stock-sync"}, {"name": "shop-flows.orders", "renamed_from": "shop-flows.orders-sync"}]
    installed(site.store, site.context, "1.4", definitions_of("1.4", flows=flows))

    shown = page(client, f"{PACKAGE}/versions/1.4/switch")

    assert words(shown, "h1") == ["Switch shop-flows to 1.4?"]
    assert [row(shown, name) for name in words(shown, "tbody th")] == [
        ["shop-flows.stock-sync", "added starts switched off"],
        ["shop-flows.orders", "renamed from shop-flows.orders-sync, off"],
    ]
    assert words(shown, ".actions a") == ["Keep 1.2"]
    assert state_of(site.store, site.context).state == "none"


def test_a_dropped_flow_and_one_that_stays_are_named(site: Site, client: TestClient):
    both = [{"name": "shop-flows.orders-sync"}, {"name": "shop-flows.returns-sync"}]
    installed(site.store, site.context, "1.4", definitions_of("1.4", flows=both))
    switched_on(site.store, site.context, "1.4")
    installed(site.store, site.context, "1.5")

    shown = page(client, f"{PACKAGE}/versions/1.5/switch")

    assert row(shown, "shop-flows.returns-sync")[1] == "dropped stops, and its work not yet started is cancelled"
    assert row(shown, "shop-flows.orders-sync")[1] == "stays off"


def test_a_confirmed_switch_shows_on_the_package_s_page(site: Site, client: TestClient):
    answer = press(client, page(client, CONFIRM), "Switch to 1.3")

    assert (answer.status_code, answer.headers["location"]) == (303, PACKAGE)
    shown = page(client, PACKAGE)
    assert (fact(shown, "Switched on"), fact(shown, "Switch")) == ("1.2", "switching to 1.3")
    assert words(shown, ".switching p") == [f"Switching to 1.3: waiting for a worker. {package_views.START_A_WORKER}"]
    assert shown.select_one("meta[http-equiv=refresh]") is None
    assert row(shown, "1.3")[4] == ""


def test_with_a_worker_the_page_says_what_serves_meanwhile(site: Site, client: TestClient):
    start_worker(site.store, site.context, "1.0", ())
    press(client, page(client, CONFIRM), "Switch to 1.3")

    shown = page(client, PACKAGE)

    assert words(shown, ".switching p") == ["Switching to 1.3: 1.2 serves until a worker has started 1.3."]
    assert shown.select_one("meta[http-equiv=refresh]") is not None


def _time_passes(site: Site, minutes: float) -> None:
    """Moves every open session's last use `minutes` back, as if that long had passed since."""
    with psycopg.connect(site.url) as connection:
        connection.execute(
            "UPDATE fcon.session SET last_seen_at = last_seen_at - make_interval(secs => %s) WHERE ended_at IS NULL",
            [minutes * 60],
        )


def test_a_page_left_open_during_a_switch_is_still_signed_out_for_idleness(site: Site, client: TestClient):
    """The owner, 23-Dec-2026: the page's own refresh is not use, so the idle sign-out works as usual."""
    start_worker(site.store, site.context, "1.0", ())
    press(client, page(client, CONFIRM), "Switch to 1.3")
    refresh = page(client, PACKAGE).select_one("meta[http-equiv=refresh]")
    assert refresh is not None
    refreshed = str(refresh["content"]).split("url=", 1)[1]

    _time_passes(site, 11 * 60 + 54)
    assert client.get(refreshed).status_code == 200
    _time_passes(site, 6)

    answer = client.get(refreshed)

    assert (answer.status_code, answer.headers["location"].split("?")[0]) == (303, "/sign-in")


def test_a_page_a_person_opens_is_use(site: Site, client: TestClient):
    _time_passes(site, 11 * 60 + 54)
    assert client.get(PACKAGE).status_code == 200
    _time_passes(site, 6)

    assert client.get(PACKAGE).status_code == 200


def test_a_switch_confirmed_twice_is_made_once(site: Site, client: TestClient):
    shown = page(client, CONFIRM)

    first = press(client, shown, "Switch to 1.3")
    version = state_of(site.store, site.context).row_version
    second = press(client, shown, "Switch to 1.3")

    assert (first.status_code, second.status_code) == (303, 303)
    assert state_of(site.store, site.context).row_version == version


def test_a_switch_of_a_package_changed_since_is_refused(site: Site, client: TestClient):
    shown = page(client, CONFIRM)
    installed(site.store, site.context, "1.4")
    switch(site.store, operator(site.context), "shop-flows", "1.4")

    answer = press(client, shown, "Switch to 1.3")

    assert alert_of(answer) == (409, CHANGED)
    assert fact(soup(answer.text), "Switch") == "switching to 1.4"
    assert soup(answer.text).select_one("meta[http-equiv=refresh]") is None


def test_the_switch_a_confirmation_would_replace_is_named(site: Site, client: TestClient):
    installed(site.store, site.context, "1.4")
    switch(site.store, operator(site.context), "shop-flows", "1.4")

    assert "This takes the place of the switch to 1.4." in words(page(client, CONFIRM), "main p")


def test_a_first_switch_says_nothing_serves_yet(empty_database_url: str):
    site = a_site(empty_database_url)
    installed(site.store, site.context, "1.3")
    with signed_in(site) as client:
        shown = page(client, CONFIRM)
        assert words(shown, "main p") == [
            "No version of shop-flows is switched on yet. 1.3 serves once a worker has started it."
        ]
        press(client, shown, "Switch to 1.3")
        start_worker(site.store, site.context, "1.0", ())

        assert words(page(client, PACKAGE), ".switching p") == [
            "Switching to 1.3: nothing serves until a worker has started 1.3."
        ]


class ErpSettings(fc.Settings):
    """The settings of a source reading through `shop-api`: one secret, its key."""

    api_key: fc.Secret = fc.Secret("api-key")


def _needing_a_secret(version: str) -> bytes:
    """A version whose dataset reads through the connection shop-api, which needs the secret api-key, and waits for stock."""
    source = {
        "class": "shop.Orders",
        "described": {},
        "settings_schema": ErpSettings.schema(),
        "connection": "shop-api",
    }
    datasets = [{"name": "shop-flows.orders", "key": ["id"], "source": source}]
    return definitions_of(version, flows=WAITING, datasets=datasets)


def test_what_stops_a_switch_leads_to_where_it_is_fixed(site: Site, client: TestClient):
    stock = definitions_of("2.0", package="stock-flows", flows=STOCK)
    installed(site.store, site.context, "2.0", stock, package="stock-flows")
    switched_on(site.store, site.context, "2.0", package="stock-flows")
    switch_on_flow(site.store, site.context, "shop-flows.orders-sync")
    installed(site.store, site.context, "1.4", _needing_a_secret("1.4"))

    shown = page(client, f"{PACKAGE}/versions/1.4/switch")

    assert words(shown, ".alert li") == [
        "the connection shop-api has no value for its secret api-key. Open shop-api",
        (
            "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off."
            " Switch shop-flows.orders-sync off first, or switch stock-flows.stock-feed on. Open stock-flows.stock-feed"
        ),
    ]
    assert [link["href"] for link in shown.select(".alert a")] == [
        "/connections/shop-api",
        "/flows/stock-flows.stock-feed",
    ]
    assert (words(shown, "main > p"), words(shown, "main .actions button")) == (["1.2 stays switched on."], [])
    assert client.get("/connections/shop-api?secret=api-key").status_code == 200


def test_what_stops_a_switch_leaves_another_in_progress(site: Site, client: TestClient):
    a_version(site.store, site.context, "1.4")
    switch(site.store, operator(site.context), "shop-flows", "1.3")

    shown = page(client, f"{PACKAGE}/versions/1.4/switch")

    assert words(shown, "main > p") == ["1.2 stays switched on, and the switch to 1.3 stays as it is."]


def test_a_version_not_ready_by_the_time_it_is_confirmed_is_refused(site: Site, client: TestClient):
    shown = page(client, CONFIRM)
    withdraw(site.store, operator(site.context), "shop-flows", "1.3")

    status, alert = alert_of(press(client, shown, "Switch to 1.3"))

    assert status == 409
    assert alert == (
        "shop-flows 1.3 can't be switched on yet: shop-flows 1.3 is withdrawn."
        " Publish a new version with the fix, install it, then switch to that. Open shop-flows"
    )


@pytest.mark.parametrize(
    ("version", "said"),
    [("1.2", "shop-flows 1.2 is already switched on."), ("1.3", "shop-flows 1.3 is already on its way.")],
)
def test_a_version_on_or_on_its_way_leaves_nothing_to_confirm(site: Site, client: TestClient, version: str, said: str):
    switch(site.store, operator(site.context), "shop-flows", "1.3")

    shown = page(client, f"{PACKAGE}/versions/{version}/switch")

    assert (words(shown, "main > p"), words(shown, ".actions button"), words(shown, ".actions a")) == (
        [said],
        [],
        ["Back to shop-flows"],
    )


# -- a switch in progress or failed ------------------------------------------------------------


def test_a_failed_switch_is_tried_again_then_cancelled(site: Site, client: TestClient):
    failed(site)
    shown = page(client, PACKAGE)
    assert words(shown, ".switching p") == ["Failed to switch to 1.3: no free host slot. 1.2 still serves."]

    assert press(client, shown, "Try again").status_code == 303
    again = page(client, PACKAGE)
    assert fact(again, "Switch") == "switching to 1.3"
    assert press(client, again, "Cancel the switch").status_code == 303
    assert fact(page(client, PACKAGE), "Switch") == "none in progress"


def test_a_failed_first_switch_says_only_why(empty_database_url: str):
    site = a_site(empty_database_url)
    installed(site.store, site.context, "1.3")
    failed(site)

    with signed_in(site) as client:
        assert words(page(client, PACKAGE), ".switching p") == ["Failed to switch to 1.3: no free host slot."]


def test_a_cancel_pressed_twice_cancels_once(site: Site, client: TestClient):
    switch(site.store, operator(site.context), "shop-flows", "1.3")
    shown = page(client, PACKAGE)
    press(client, shown, "Cancel the switch")

    assert press(client, shown, "Cancel the switch").status_code == 303
    assert [each for each in site.audited("fcon.published_version") if each[1] == "refused"] == []


def test_a_switch_that_keeps_failing_says_how_often_and_why(site: Site, client: TestClient):
    switch(site.store, operator(site.context), "shop-flows", "1.3")
    before = page(client, PACKAGE)
    state = state_of(site.store, site.context)
    assert state.target_version_id is not None
    for _ in range(2):
        count_failed_start(site.store, site.context, state.package_id, state.target_version_id, "no free host slot")

    [said] = words(page(client, PACKAGE), ".switching p")

    assert said.endswith("2 of 10 starts failed, the last: no free host slot.")
    assert press(client, before, "Cancel the switch").status_code == 303  # a failed start is no one's change


# -- a protected environment -------------------------------------------------------------------


def test_a_protected_environment_asks_why(site: Site):
    with signed_in(site, protected=True) as client:
        shown = page(client, CONFIRM)

        refused = press(client, shown, "Switch to 1.3", reason=" ")
        assert alert_of(refused) == (400, "Staging needs a reason for every change.")
        assert state_of(site.store, site.context).state == "none"

        assert press(client, shown, "Switch to 1.3", reason="the new\tstock feed").status_code == 303

    assert site.audited("fcon.package_state")[-1][1:] == ("update", "the new stock feed")


@pytest.mark.parametrize("reason", ["x" * 501, "a\x00b", "two\nlines"], ids=["long", "nul", "lines"])
def test_a_reason_the_api_would_refuse_is_refused(site: Site, reason: str):
    with signed_in(site, protected=True) as client:
        assert press(client, page(client, CONFIRM), "Switch to 1.3", reason=reason).status_code == 400

    assert state_of(site.store, site.context).state == "none"


def test_a_page_asking_a_reason_does_not_refresh_it_away(site: Site):
    a_version(site.store, site.context, "1.4")
    install(site.store, operator(site.context), InstallAsked("shop-flows", "1.4"))
    switch(site.store, operator(site.context), "shop-flows", "1.3")
    start_worker(site.store, site.context, "1.0", ())

    with signed_in(site, protected=True) as client:
        shown = page(client, PACKAGE)

        assert shown.select_one("meta[http-equiv=refresh]") is None
        assert words(shown, "main > .notice") == ["Installing shop-flows 1.4. Reload to see whether it is done."]
        assert press(client, shown, "Cancel the switch", reason="not today").status_code == 303
