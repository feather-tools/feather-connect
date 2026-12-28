"""The Sync by ID pages through the whole app, signed in (sync-by-id, design decision 5, § Threats; issue 208).

The tab beside a dataset's Slices and Settings, for an operator, on a dataset fed by events whose
source fetches by key; the form with every route ticked; a sync sent, answered with its answers
page, once however often the form is sent; refusals answered on the form, the typed input kept;
a viewer refused, audited; a form without its token refused.
"""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, fact, page, row, signed_in, soup, text_of, words
from server_kit import PushedCatalog, a_pushed_catalog

from fcon_server.catalog.operator_settings import set_setting
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

REASON = "the warehouse lost it"


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def shop(site: Site) -> PushedCatalog:
    """A dataset of trigger events, which its source fetches by key, sent to the routes warehouse and crm."""
    return a_pushed_catalog(site.store, site.context, event_kind="trigger", routes=("warehouse", "crm"))


@pytest.fixture
def olive(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


@pytest.fixture
def vera(site: Site) -> Iterator[TestClient]:
    """vera, a viewer, signed in."""
    with signed_in(site, "vera") as client:
        yield client


def dataset_path(catalog: PushedCatalog) -> str:
    return f"/data/{catalog.dataset}"


def sync_path(catalog: PushedCatalog) -> str:
    return f"{dataset_path(catalog)}/sync"


def route(catalog: PushedCatalog, name: str) -> str:
    return catalog.dataset.split(".")[0] + "." + name


def the_form(shown: BeautifulSoup) -> Tag:
    form = shown.select_one("main form[method=post]")
    assert form is not None
    return form


def fields_of(form: Tag) -> list[tuple[str, str]]:
    """What the form sends as a browser does: its hidden and text fields, the boxes ticked, the text area."""
    sent: list[tuple[str, str]] = []
    for each in form.select("input[name], textarea[name]"):
        if each.get("type") == "checkbox" and not each.has_attr("checked"):
            continue
        value = each.get_text() if each.name == "textarea" else str(each.get("value", ""))
        sent.append((str(each["name"]), value))
    return sent


def send(client: TestClient, shown: BeautifulSoup, *, routes: list[str] | None = None, **typed: str) -> Response:
    """Sends the sync form as it is on the page, with the fields `typed` and, if given, only `routes` ticked."""
    form = the_form(shown)
    sent = [
        (name, value) for name, value in fields_of(form) if name not in typed and (routes is None or name != "route")
    ]
    sent += [("route", each) for each in routes or []] + list(typed.items())
    data: dict[str, list[str]] = {}
    for name, value in sent:
        data.setdefault(name, []).append(value)
    return client.post(str(form["action"]), data=data)


def syncs(site: Site, catalog: PushedCatalog) -> list[tuple[object, ...]]:
    with psycopg.connect(site.url) as connection:
        return connection.execute(
            "SELECT id, keys, is_force, reason FROM fcon.sync_request WHERE dataset_id = %s ORDER BY created_at",
            (catalog.dataset_id,),
        ).fetchall()


# -- the tab -----------------------------------------------------------------------------------


def test_an_operator_has_the_sync_tab_between_slices_and_settings(shop: PushedCatalog, olive: TestClient):
    assert words(page(olive, dataset_path(shop)), ".tabs a") == ["Slices", "Sync by ID", "Settings"]


def test_the_settings_page_has_the_sync_tab_too(shop: PushedCatalog, olive: TestClient):
    assert words(page(olive, f"{dataset_path(shop)}/settings"), ".tabs a") == ["Slices", "Sync by ID", "Settings"]


def test_a_viewer_has_no_sync_tab(shop: PushedCatalog, vera: TestClient):
    assert words(page(vera, dataset_path(shop)), ".tabs a") == ["Slices", "Settings"]


def test_a_dataset_whose_events_are_whole_records_has_no_sync_tab(site: Site, olive: TestClient):
    full = a_pushed_catalog(site.store, site.context, event_kind="full")

    assert words(page(olive, dataset_path(full)), ".tabs a") == ["Slices", "Settings"]


# -- the form ----------------------------------------------------------------------------------


def test_the_sync_page_is_its_own_tab(shop: PushedCatalog, olive: TestClient):
    assert words(page(olive, sync_path(shop)), ".tabs [aria-current=page]") == ["Sync by ID"]


def test_the_form_shows_the_datasets_facts(shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    assert "Key" in words(shown, ".facts dt")


def test_the_form_ticks_every_route_of_the_dataset(shop: PushedCatalog, olive: TestClient):
    boxes = page(olive, sync_path(shop)).select("fieldset input[name=route]")

    assert sorted((str(box["value"]), box.has_attr("checked")) for box in boxes) == [
        (route(shop, "crm"), True),
        (route(shop, "warehouse"), True),
    ]


def test_the_routes_group_is_named(shop: PushedCatalog, olive: TestClient):
    assert words(page(olive, sync_path(shop)), "fieldset legend") == ["Routes to force push to"]


def test_a_paused_route_says_until_when(site: Site, shop: PushedCatalog, olive: TestClient):
    set_setting(
        site.store,
        site.as_role(Role.OPERATOR),
        route(shop, "warehouse"),
        "paused-until",
        "2099-01-01T00:00:00+00:00",
        protected=False,
    )

    labels = words(page(olive, sync_path(shop)), "fieldset label")

    assert [each for each in labels if "warehouse" in each] == [
        f"{route(shop, 'warehouse')} paused until 2099-01-01 00:00:00 UTC"
    ]


def test_each_drawing_of_the_form_carries_a_new_sync_id(shop: PushedCatalog, olive: TestClient):
    first, second = (page(olive, sync_path(shop)).select_one("input[name=request]") for _ in range(2))

    assert first is not None and second is not None
    assert UUID(str(first["value"])) != UUID(str(second["value"]))


def test_a_viewer_is_refused_the_sync_page_audited(site: Site, shop: PushedCatalog, vera: TestClient):
    answer = vera.get(sync_path(shop))

    assert answer.status_code == 403
    assert site.audited("fcon.tenant")[-1][1:] == ("refused", "not allowed to sync records by id")


def test_a_dataset_that_can_not_fetch_by_key_has_no_sync_page(site: Site, olive: TestClient):
    full = a_pushed_catalog(site.store, site.context, event_kind="full")

    assert olive.get(sync_path(full)).status_code == 404


# -- a sync sent -------------------------------------------------------------------------------


def test_a_sync_is_answered_with_its_answers_page(site: Site, shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    answer = send(olive, shown, ids="1001, 1002\n1003")

    [(sync_id, keys, is_force, _)] = syncs(site, shop)
    assert (keys, is_force) == (["1001", "1002", "1003"], False)
    assert (answer.status_code, answer.headers["location"]) == (303, f"{dataset_path(shop)}/syncs/{sync_id}")


def test_the_form_sent_twice_makes_one_sync(site: Site, shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    first, second = (send(olive, shown, ids="1001") for _ in range(2))

    assert len(syncs(site, shop)) == 1
    assert (second.status_code, second.headers["location"]) == (303, first.headers["location"])


def test_a_force_push_goes_to_the_routes_ticked(site: Site, shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    send(olive, shown, routes=[route(shop, "warehouse")], ids="1001", force="on", reason=REASON)

    [(sync_id, _, is_force, reason)] = syncs(site, shop)
    with psycopg.connect(site.url) as connection:
        ticked = connection.execute("SELECT route_id FROM fcon.sync_route WHERE sync_request_id = %s", (sync_id,))
        assert [row[0] for row in ticked] == [shop.routes["warehouse"]]
    assert (is_force, reason) == (True, REASON)


def test_a_sync_with_no_reason_keeps_none(site: Site, shop: PushedCatalog, olive: TestClient):
    send(olive, page(olive, sync_path(shop)), ids="1001")

    assert syncs(site, shop)[0][3] is None


# -- refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "words_said"),
    [
        ({"ids": " ".join(str(n) for n in range(101))}, ("at most 100 ids", "split the list")),
        ({"ids": "1001", "force": "on"}, ("a force push needs a reason",)),
        ({"ids": " \n "}, ("give at least one id",)),
    ],
    ids=["101-ids", "force-without-reason", "no-id"],
)
def test_a_sync_breaking_a_rule_is_answered_on_the_form(
    site: Site, shop: PushedCatalog, olive: TestClient, typed: dict[str, Any], words_said: tuple[str, ...]
):
    status, alert = alert_of(send(olive, page(olive, sync_path(shop)), **typed))

    assert status == 400
    assert all(each in alert.lower() for each in words_said), alert
    assert syncs(site, shop) == []


def test_a_route_not_the_datasets_is_answered_on_the_form(shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    status, alert = alert_of(send(olive, shown, routes=["shop.elsewhere"], ids="1001", force="on", reason=REASON))

    assert (status, "is not a route of" in alert) == (400, True)


def test_a_force_push_with_no_route_ticked_is_answered_on_the_form(site: Site, shop: PushedCatalog, olive: TestClient):
    status, alert = alert_of(
        send(olive, page(olive, sync_path(shop)), routes=[], ids="1001", force="on", reason=REASON)
    )

    assert (status, alert) == (400, "Tick at least one route to force push to.")
    assert syncs(site, shop) == []


def test_a_refused_form_keeps_what_was_typed(shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    answer = send(olive, shown, routes=[route(shop, "crm")], ids="1001 1002", force="on", reason="  ")

    again = the_form(soup(answer.text))
    assert dict(fields_of(again)) | {"route": ""} == dict(fields_of(the_form(shown))) | {
        "ids": "1001 1002",
        "force": "on",
        "reason": "  ",
        "route": "",
    }
    assert [str(box["value"]) for box in again.select("input[name=route][checked]")] == [route(shop, "crm")]


def test_a_sync_id_of_another_dataset_is_refused(site: Site, shop: PushedCatalog, olive: TestClient):
    other = a_pushed_catalog(site.store, site.context, event_kind="trigger")
    used = page(olive, sync_path(other))
    send(olive, used, ids="1001")
    request = used.select_one("input[name=request]")
    assert request is not None

    status, alert = alert_of(send(olive, page(olive, sync_path(shop)), ids="1001", request=str(request["value"])))

    assert (status, "another dataset" in alert) == (409, True)


def test_a_form_whose_sync_id_is_not_one_is_refused(site: Site, shop: PushedCatalog, olive: TestClient):
    answer = send(olive, page(olive, sync_path(shop)), ids="1001", request="not-a-sync-id")

    assert answer.status_code == 400
    assert syncs(site, shop) == []


def test_a_viewers_sync_is_refused_audited(site: Site, shop: PushedCatalog, olive: TestClient, vera: TestClient):
    shown = page(olive, sync_path(shop))
    token = page(vera, "/").select_one(".top input[name=csrf_token]")
    assert token is not None
    sent = dict(fields_of(the_form(shown))) | {"ids": "1001", "csrf_token": str(token["value"])}

    answer = vera.post(sync_path(shop), data=sent)

    assert answer.status_code == 403
    assert site.audited("fcon.tenant")[-1][1:] == ("refused", "not allowed to sync records by id")
    assert syncs(site, shop) == []


def test_a_form_without_its_token_is_refused(site: Site, shop: PushedCatalog, olive: TestClient):
    sent = dict(fields_of(the_form(page(olive, sync_path(shop))))) | {"ids": "1001", "csrf_token": "forged"}

    assert olive.post(sync_path(shop), data=sent).status_code == 403
    assert syncs(site, shop) == []


# -- the recent syncs --------------------------------------------------------------------------


def test_the_recent_syncs_list_a_sync_made(shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]

    shown = page(olive, sync_path(shop))

    assert words(shown, "table caption") == ["Recent syncs"]
    asked, *rest = row(shown, words(shown, "tbody th")[0])
    assert (asked.endswith("UTC"), rest) == (True, ["olive", "1001", "no", "1 waiting"])
    assert [str(link["href"]) for link in shown.select("tbody a")] == [answers]


# -- the answers page --------------------------------------------------------------------------


def answered(site: Site, answers: str, outcome: str) -> None:
    """Every id of the sync at `answers` answered `outcome`, as a seal leaves its event."""
    with psycopg.connect(site.url) as connection:
        connection.execute(
            "UPDATE fcon.inbox_event SET state = 'done', outcome = %s WHERE sync_request_id = %s",
            (outcome, answers.rsplit("/", 1)[1]),
        )


def test_the_answers_page_names_who_asked(shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]

    assert fact(page(olive, answers), "Asked by") == "olive"


def test_the_answers_page_names_a_force_push_and_its_reason(shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))
    answers = send(olive, shown, routes=[route(shop, "warehouse")], ids="1001", force="on", reason=REASON)

    found = page(olive, answers.headers["location"])

    assert (fact(found, "Force push"), fact(found, "Reason")) == ("yes, to warehouse", REASON)


def test_the_answers_page_answers_each_id_in_the_order_given(shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1002 1001").headers["location"]

    shown = page(olive, answers)

    assert words(shown, "table caption") == ["Answers"]
    assert words(shown, "thead th") == ["Id", "Answer", "Sent to"]
    assert [row(shown, key) for key in ("1002", "1001")] == [
        ["1002", "Waiting: the flow reading it is switched off", ""],
        ["1001", "Waiting: the flow reading it is switched off", ""],
    ]


def test_the_answers_page_refreshes_while_an_id_waits(shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]

    refresh = page(olive, answers).select_one("head meta[http-equiv=refresh]")

    assert refresh is not None and refresh["content"] == "2"


def test_the_answers_page_stays_once_every_id_is_answered(site: Site, shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]
    answered(site, answers, "not_found")

    shown = page(olive, answers)

    assert (shown.select("meta[http-equiv=refresh]"), fact(shown, "Answered")) == ([], "1 of 1 id")


def test_an_id_the_hub_holds_links_to_its_record(site: Site, shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]
    answered(site, answers, "unchanged")

    links = page(olive, answers).select("tbody th a")

    assert [str(link["href"]) for link in links] == [f"{dataset_path(shop)}/record?key=1001"]


def test_the_answers_page_names_the_syncs_time(shop: PushedCatalog, olive: TestClient):
    answers = send(olive, page(olive, sync_path(shop)), ids="1001").headers["location"]

    shown = page(olive, answers)

    [heading] = words(shown, "h1")
    assert heading.startswith("Sync of ") and heading.endswith("UTC")
    assert words(shown, ".tabs [aria-current=page]") == ["Sync by ID"]


def test_a_sync_of_another_dataset_has_no_answers_page_here(site: Site, shop: PushedCatalog, olive: TestClient):
    other = a_pushed_catalog(site.store, site.context, event_kind="trigger")
    answers = send(olive, page(olive, sync_path(other)), ids="1001").headers["location"]
    sync_id = answers.rsplit("/", 1)[1]

    assert olive.get(f"{dataset_path(shop)}/syncs/{sync_id}").status_code == 404


@pytest.mark.parametrize("sync_id", ["not-an-id", "00000000-0000-0000-0000-000000000000"], ids=["no-id", "no-sync"])
def test_an_answers_address_that_names_no_sync_is_not_found(shop: PushedCatalog, olive: TestClient, sync_id: str):
    assert olive.get(f"{dataset_path(shop)}/syncs/{sync_id}").status_code == 404


def test_a_name_on_the_form_is_printed_as_text(shop: PushedCatalog, olive: TestClient):
    shown = page(olive, sync_path(shop))

    answer = send(olive, shown, ids="<b>1001</b>", force="on")

    textarea = soup(answer.text).select_one("textarea[name=ids]")
    assert textarea is not None and text_of(textarea) == "<b>1001</b>"
