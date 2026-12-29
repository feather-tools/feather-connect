"""The Data pages through the whole app, signed in (dashboard-pages, design decisions 1 to 4; R7.6, R7.16, R10.5).

The datasets, a dataset's slices and settings, a slice's versions, two of them compared and one
record followed, for a viewer; the links only an operator has; a dataset's settings changed by an
operator and by no viewer. Every address that names nothing answers 404, and one that asks for
what can't be, the page with the reason in words.
"""

from collections.abc import Iterator
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
import server_kit
from bs4 import BeautifulSoup
from data_kit import DAY_18, define_also, mark, name_of, refuse, slice_id_of
from delivery_kit import try_again
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, text_of, words
from server_kit import Ledger, a_catalog, a_pushed_catalog, an_order

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server import data_views
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.data import browsing, comparing, history
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.data.versions import Dataset
from fcon_server.store.tables import TENANT
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def orders(site: Site) -> Ledger:
    """A dataset by day in the pages' tenant, delivered to the route `warehouse`."""
    dataset_id, routes = a_catalog(site.store, site.context, {"warehouse": {}})
    return Ledger(site.store, site.context, dataset_id, routes["warehouse"])


@pytest.fixture
def vera(site: Site) -> Iterator[TestClient]:
    """vera, a viewer, signed in."""
    with signed_in(site, "vera") as client:
        yield client


@pytest.fixture
def olive(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


def path_of(ledger: Ledger) -> str:
    return f"/data/{name_of(ledger)}"


def slice_path(ledger: Ledger, day: str = "2026-10-18") -> str:
    return f"{path_of(ledger)}/slices/{slice_id_of(ledger, day)}"


def links(shown: BeautifulSoup, selector: str = "main a") -> list[str]:
    """The addresses of the links the selector finds."""
    return [str(each["href"]) for each in shown.select(selector)]


# -- the datasets ------------------------------------------------------------------------------


def test_the_datasets_are_listed_with_their_slices_and_last_version(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001), an_order(1002, day="2026-10-19"))
    name = name_of(orders)

    shown = page(vera, "/data")

    line = row(shown, name)
    assert line[:4] == [name, f"{name}-copy", "2", "1"]
    assert line[4].endswith("UTC")
    assert links(shown, "tbody a") == [path_of(orders)]
    assert words(shown, ".sidebar [aria-current]") == ["Data"]


def test_a_dataset_never_read_and_one_no_longer_in_the_code_say_so(site: Site, orders: Ledger, vera: TestClient):
    name = name_of(orders)
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [orders.dataset_id])

    assert row(page(vera, "/data"), f"{name} no longer in the code") == [
        f"{name} no longer in the code",
        f"{name}-copy",
        "0",
        "never read",
        "",
    ]


def test_with_no_dataset_the_page_says_where_they_come_from(vera: TestClient):
    assert "No dataset yet." in words(page(vera, "/data"), "main")[0]


def test_the_datasets_go_on_a_page_at_a_time(
    site: Site, orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch
):
    a_catalog(site.store, site.context, {})
    monkeypatch.setattr(browsing, "PAGE", 1)

    first = page(vera, "/data")
    second = page(vera, links(first, ".paging a")[0])

    assert words(first, ".paging a") == ["Next"]
    assert words(second, ".paging a") == ["First"]
    assert {*words(first, "tbody th"), *words(second, "tbody th")} >= {name_of(orders)}
    assert links(second, ".paging a") == ["/data"]


# -- a dataset ---------------------------------------------------------------------------------


def test_a_dataset_shows_its_slices_and_what_reads_and_sends_it(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001), an_order(1002), an_order(1003, day="2026-10-19"))
    name = name_of(orders)

    shown = page(vera, path_of(orders))

    assert [line[:3] for line in (row(shown, "19 Oct 2026"), row(shown, "18 Oct 2026"))] == [
        ["19 Oct 2026", "1", "1"],
        ["18 Oct 2026", "1", "2"],
    ]
    assert (fact(shown, "Flow"), fact(shown, "Key"), fact(shown, "Slices are by")) == (
        f"{name}-copy",
        "order_id",
        "day",
    )
    assert fact(shown, "Routes") == name_of(orders, orders.route_id)
    assert words(shown, ".tabs a") == ["Slices", "Settings"]
    assert links(shown, ".facts a") == []  # a viewer may open none of them


def test_an_operator_has_the_links_to_the_flow_and_the_routes(orders: Ledger, olive: TestClient):
    define_also(orders)

    shown = page(olive, path_of(orders))

    assert links(shown, ".facts a") == [f"/flows/{name_of(orders)}-copy", f"/routes/{name_of(orders, orders.route_id)}"]
    assert "No slice yet." in words(shown, "main")[0]


# -- a dataset's triggers (#207) -----------------------------------------------------------------


def triggers(shown: BeautifulSoup) -> list[list[str]]:
    """The rows of the Triggers table, each its cells' words."""
    [table] = [each for each in shown.select("table") if each.caption and text_of(each.caption) == "Triggers"]
    return [[text_of(cell) for cell in line.select(":scope > th, :scope > td")] for line in table.select("tbody tr")]


def test_a_polled_dataset_with_webhooks_and_a_comparison_shows_its_triggers(site: Site, olive: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, polled_with="pushes and compare", schedule="every 1m")
    [flow] = catalog.flows

    shown = page(olive, f"/data/{catalog.dataset}")

    assert triggers(shown) == [
        ["Poll", "every 1m", "the flow's code", "Change Poll"],
        ["Webhook", "when the source sends one", "the dataset's code", ""],
        ["Full comparison", "0 2 * * *", "the dataset's code", "Change Full comparison"],
    ]
    assert links(shown, "tbody a") == [  # the dataset has no slice yet: its triggers are the only table
        f"/flows/{catalog.dataset.split('.')[0]}.{flow}?edit=schedule",
        f"/data/{catalog.dataset}/settings?edit=full-comparison-schedule",
    ]


def test_a_comparison_set_by_an_operator_says_so(site: Site, vera: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, polled_with="compare", schedule="every 1m")
    operator = site.as_role(Role.OPERATOR)
    set_setting(site.store, operator, catalog.dataset, "full-comparison-schedule", "0 3 * * *", protected=False)

    assert triggers(page(vera, f"/data/{catalog.dataset}")) == [
        ["Poll", "every 1m", "the flow's code"],
        ["Full comparison", "0 3 * * *", "an operator"],
    ]


def test_a_viewers_triggers_table_has_no_column_of_changes(site: Site, vera: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, polled_with="compare", schedule="every 1m")

    shown = page(vera, f"/data/{catalog.dataset}")

    [table] = [each for each in shown.select("table") if each.caption and text_of(each.caption) == "Triggers"]
    assert [text_of(cell) for cell in table.select("thead th")] == ["Trigger", "Schedule", "Set by"]


def test_a_pushed_dataset_shows_its_events_with_the_flows_schedule_as_their_comparison(site: Site, vera: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, schedule="every 1h")

    assert triggers(page(vera, f"/data/{catalog.dataset}")) == [
        ["Events", "when the source sends one; full comparison every 1h", "the flow's code"],
    ]


def test_a_dataset_no_flow_reads_shows_no_triggers(site: Site, vera: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, flows=())

    assert words(page(vera, f"/data/{catalog.dataset}"), "caption") == []


SLICES = 'table:has(> caption:-soup-contains("Slices")) tbody th'  # the slices' rows, not the triggers'


def test_the_slices_go_on_a_page_at_a_time(orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch):
    orders.read_in(an_order(1001), an_order(1003, day="2026-10-19"))
    monkeypatch.setattr(browsing, "PAGE", 1)

    first = page(vera, path_of(orders))
    second = page(vera, links(first, ".paging a")[0])

    assert (words(first, SLICES), words(second, SLICES)) == (["19 Oct 2026"], ["18 Oct 2026"])
    assert links(second, ".paging a") == [path_of(orders)]


def test_a_name_is_printed_as_text(site: Site, orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001) | {"note": "<script>alert(1)</script>"})

    answer = vera.get(f"{path_of(orders)}/record", params={"key": "1001"})

    assert "<script>" not in answer.text
    assert row(soup(answer.text), "note")[1] == "<script>alert(1)</script>"
    unknown = vera.get(f"{path_of(orders)}/record", params={"key": "<b>9"})
    assert "<b>9" not in unknown.text


# -- a slice's versions ------------------------------------------------------------------------


def test_a_slices_versions_show_what_each_changed_and_what_came_of_it(orders: Ledger, vera: TestClient):
    orders.apply(orders.seal(an_order(1001), an_order(1002), an_order(1003)))
    orders.seal(an_order(1002, amount="12.00"))
    route = name_of(orders, orders.route_id)

    shown = page(vera, slice_path(orders))

    versions = [(line[0], *line[2:]) for line in (row(shown, "2"), row(shown, "1"))]
    assert versions == [
        ("2", "0", "1", "0", "0", f"waiting {route}", "Compare with 1"),
        ("1", "3", "0", "0", "0", f"applied {route}", "Compare with 0"),
    ]
    assert words(shown, "h1") == [f"{name_of(orders)}, 18 Oct 2026"]
    assert (fact(shown, "Records now"), fact(shown, "Last version")) == ("3", "2")
    assert not [each for each in links(shown) if each.startswith("/deliveries")]


def test_an_operator_has_the_link_to_each_delivery(orders: Ledger, olive: TestClient):
    delivery_id = orders.seal(an_order(1001))

    assert f"/deliveries/{delivery_id}" in links(page(olive, slice_path(orders)))


def test_a_version_no_longer_kept_says_so_and_is_not_compared(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))
    mark(orders, 1, "expired")

    line = row(page(vera, slice_path(orders)), "1 records no longer kept")

    assert line[-1] == ""


def test_the_versions_go_on_a_page_at_a_time(orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch):
    for amount in ("1.00", "2.00"):
        orders.read_in(an_order(1001, amount=amount))
    monkeypatch.setattr(browsing, "PAGE", 1)

    first = page(vera, slice_path(orders))
    second = page(vera, links(first, ".paging a")[0])

    assert (words(first, ".paging a"), words(second, ".paging a")) == (["Older"], ["Newest"])
    assert (words(first, "tbody th"), words(second, "tbody th")) == (["2"], ["1"])


# -- two versions compared ---------------------------------------------------------------------


def test_the_form_compares_the_two_versions_typed(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001), an_order(1002))
    orders.read_in(an_order(1002, amount="12.00"))
    form = form_of(page(vera, slice_path(orders)), "Compare")
    typed = {str(each["name"]): str(each["value"]) for each in form.select("input")}

    assert typed == {"from": "1", "to": "2"}
    answer = vera.get(str(form["action"]), params=typed)

    shown = soup(answer.text)
    assert row(shown, "1002") == ["1002", "changed", "amount", "10.00", "12.00"]
    assert words(shown, "tbody th") == ["1002"]
    assert words(shown, "h1") == [f"{name_of(orders)}, 18 Oct 2026: versions 1 and 2"]
    assert (fact(shown, "Added"), fact(shown, "Changed"), fact(shown, "Deleted")) == ("0", "1", "0")


def test_the_versions_compare_the_same_whichever_is_typed_first(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))
    orders.read_in(an_order(1001, amount="12.00"))

    shown = page(vera, f"{slice_path(orders)}/compare?from=2&to=1")

    assert row(shown, "1001")[-2:] == ["10.00", "12.00"]


def test_a_personal_field_shows_that_it_changed_and_neither_value(orders: Ledger, olive: TestClient):
    define_also(orders, personal=["customer"])
    orders.read_in(an_order(1002) | {"customer": "Asha Rao"})
    orders.read_in(an_order(1002) | {"customer": "Ravi Menon"})

    compared = olive.get(f"{slice_path(orders)}/compare?from=1&to=2")
    followed = olive.get(f"{path_of(orders)}/record?key=1002")

    assert row(soup(compared.text), "1002") == ["1002", "changed", "customer", "****", "**** changed"]
    assert "Personal fields show as ****: customer." in words(soup(compared.text), "main")[0]
    assert row(soup(followed.text), "customer") == ["customer", "****"]
    for each in ("Asha", "Ravi"):
        assert each not in compared.text + followed.text


def test_a_record_added_or_deleted_shows_one_side(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001) | {"note": "gift"}, slices=[DAY_18])
    orders.read_in(an_order(1001), an_order(1002), slices=[DAY_18])

    shown = page(vera, f"{slice_path(orders)}/compare?from=1&to=2")

    assert row(shown, "1001") == ["1001", "changed", "note", "gift", "none"]
    assert row(shown, "1002") == ["1002", "added", "amount", "", "10.00"]


def test_the_records_compared_are_narrowed_and_go_on_a_page_at_a_time(
    orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch
):
    orders.read_in(an_order(1001), an_order(1002), slices=[DAY_18])
    orders.read_in(an_order(1003), slices=[DAY_18])
    monkeypatch.setattr(comparing, "PAGE", 1)

    first = page(vera, f"{slice_path(orders)}/compare?from=1&to=2&only=deleted")
    second = page(vera, links(first, ".paging a")[0])

    assert words(first, "option[selected]") == ["deleted"]
    assert (words(first, "tbody th"), words(second, "tbody th")) == (["1001"], ["1002"])
    assert (words(first, ".paging a"), words(second, ".paging a")) == (["Next"], ["First"])
    unknown = page(vera, f"{slice_path(orders)}/compare?from=1&to=2&only=moved")
    assert words(unknown, "option[selected]") == ["all changes"]


def test_versions_with_nothing_between_them_say_so(orders: Ledger, vera: TestClient):
    for amount in ("1.00", "2.00", "1.00"):
        orders.read_in(an_order(1001, amount=amount))

    shown = page(vera, f"{slice_path(orders)}/compare?from=1&to=3")

    assert "No record differs between the two." in words(shown, "main")[0]


def test_versions_no_longer_kept_are_told_in_words(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))
    orders.read_in(an_order(1001, amount="2.00"))
    mark(orders, 1, "expired")

    status, text = alert_of(vera.get(f"{slice_path(orders)}/compare?from=1&to=2"))

    assert status == 200
    assert text.startswith("These versions can't be compared: some of their records are no longer kept: ")


@pytest.mark.parametrize(
    ("asked", "status", "text"),
    [
        ("from=1&to=9", 404, "This slice has no version 9."),
        ("from=1&to=1", 400, "Type the numbers of two different versions, such as 1 and 2; 0 is before the first."),
        ("from=one&to=2", 400, "Type the numbers of two different versions, such as 1 and 2; 0 is before the first."),
        ("from=1", 400, "Type the numbers of two different versions, such as 1 and 2; 0 is before the first."),
        (
            f"from=1&to={'9' * 30}",
            400,
            "Type the numbers of two different versions, such as 1 and 2; 0 is before the first.",
        ),
    ],
)
def test_versions_that_can_not_be_compared_are_answered_on_the_slices_page(
    orders: Ledger, vera: TestClient, asked: str, status: int, text: str
):
    orders.read_in(an_order(1001))

    answer = vera.get(f"{slice_path(orders)}/compare?{asked}")

    assert alert_of(answer) == (status, text)
    assert row(soup(answer.text), "1")


# -- one record --------------------------------------------------------------------------------


def test_a_record_is_found_by_its_key_and_followed(orders: Ledger, vera: TestClient):
    orders.apply(orders.seal(an_order(1001), an_order(1002)))
    orders.apply(orders.seal(an_order(1002, amount="12.00")))
    form = form_of(page(vera, path_of(orders)), "Follow record")

    shown = soup(vera.get(str(form["action"]), params={"key": "1002"}).text)

    assert words(shown, "h1") == ["Record 1002"]
    assert (fact(shown, "State"), fact(shown, "Last changed"), fact(shown, "Slice")) == (
        "present",
        "version 2",
        "18 Oct 2026",
    )
    assert row(shown, "amount") == ["amount", "12.00"]
    route = row(shown, name_of(orders, orders.route_id))
    assert (route[1:4], route[-1].endswith("UTC")) == (["****", "W-1002", "applied"], True)
    assert row(shown, "2")[1:4] == ["18 Oct 2026", "changed", "amount"]
    assert row(shown, "1")[1:4] == ["18 Oct 2026", "added", ""]


def test_a_history_links_each_version_to_what_it_changed(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1002))
    orders.read_in(an_order(1002, amount="12.00"))

    shown = page(vera, f"{path_of(orders)}/record?key=1002")

    assert f"{slice_path(orders)}/compare?from=1&to=2" in links(shown, "tbody a")


def test_only_an_operator_sees_why_the_destination_refused_a_record(
    orders: Ledger, vera: TestClient, olive: TestClient
):
    refuse(orders, orders.seal(an_order(1002)))
    address, route = f"{path_of(orders)}/record?key=1002", name_of(orders, orders.route_id)

    seen, known = page(vera, address), page(olive, address)

    assert row(seen, route)[1:4] == ["****", "", "refused set aside, waiting for an operator"]
    assert row(known, route)[1:4] == ["****", "", "refused set aside, waiting for an operator credit limit exceeded"]
    assert [each for each in links(known) if each.startswith("/deliveries/")]
    assert not [each for each in links(seen) if each.startswith("/deliveries/")]


def test_a_moved_and_a_deleted_record_say_so(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001), an_order(1002), slices=[DAY_18])
    orders.read_in(an_order(1001), slices=[DAY_18])
    orders.read_in(an_order(1001, day="2026-10-19"))

    gone = page(vera, f"{path_of(orders)}/record?key=1002")
    moved = page(vera, f"{path_of(orders)}/record?key=1001")

    assert (fact(gone, "State"), words(gone, "caption")[0]) == ("deleted", "The record as it was deleted")
    assert row(moved, "1")[1:4] == ["19 Oct 2026", "changed", "moved from 18 Oct 2026"]


def test_a_long_history_goes_on_further_back(orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch):
    for amount in ("1.00", "2.00"):
        orders.read_in(an_order(1002, amount=amount))
    monkeypatch.setattr(history, "LOOKED_THROUGH", 1)

    first = page(vera, f"{path_of(orders)}/record?key=1002")
    second = page(vera, links(first, ".paging a")[0])

    assert words(first, ".paging a") == ["Look further back"]
    assert row(first, "2")[3] == "see its version"
    assert (words(second, ".paging a"), row(second, "1")[2]) == (["Newest"], "added")


def test_a_history_that_is_no_longer_kept_says_so(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1002))
    mark(orders, 1, "lost")

    shown = words(page(vera, f"{path_of(orders)}/record?key=1002"), "main")[0]

    assert "Its fields are no longer kept." in shown
    assert "The records of version 1 and those before it are no longer kept." in shown


def test_a_page_of_history_that_finds_no_change_says_so(
    orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch
):
    orders.read_in(an_order(1002))
    orders.read_in(an_order(1001))
    orders.read_in(an_order(1002, amount="2.00"))
    monkeypatch.setattr(history, "LOOKED_THROUGH", 1)

    first = page(vera, f"{path_of(orders)}/record?key=1002")
    second = page(vera, links(first, ".paging a")[0])

    assert "No version looked through here changed the record." in words(second, "main")[0]


def test_a_key_the_dataset_never_had_is_said_to_be(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))

    answer = vera.get(f"{path_of(orders)}/record?key=9999")

    assert alert_of(answer) == (404, f"{name_of(orders)} has no record 9999.")
    assert row(soup(answer.text), "18 Oct 2026")
    assert alert_of(vera.get(f"{path_of(orders)}/record")) == (400, "Type the key of a record.")


# -- its settings ------------------------------------------------------------------------------


def test_a_viewer_sees_a_datasets_settings_and_changes_none(site: Site, orders: Ledger, vera: TestClient):
    path = f"{path_of(orders)}/settings"

    shown = page(vera, f"{path}?edit=tries")

    assert row(shown, "tries") == ["tries", "6", "default", ""]
    assert shown.select("main table form") == []
    refused = vera.post(
        f"{path}/tries", data={"change": "set", "value": "9", "version": "0", "csrf_token": csrf_of(shown)}
    )
    assert refused.status_code == 403
    assert site.audited("fcon.tenant")[-1][1:] == ("refused", "not allowed to change settings")


def csrf_of(shown: BeautifulSoup) -> str:
    """The page's own token, as its Sign out form sends it."""
    [token] = shown.select(".top form[method=post] input[type=hidden]")
    return str(token["value"])


def test_an_operator_changes_a_setting_and_gives_it_back(orders: Ledger, olive: TestClient):
    path = f"{path_of(orders)}/settings"

    saved = press(olive, page(olive, f"{path}?edit=tries"), "Save", value="8")
    assert (saved.status_code, saved.headers["location"]) == (303, f"{path}?changed=tries")
    shown = page(olive, saved.headers["location"])
    assert row(shown, "tries")[1] == "8 The default: 6"
    assert row(shown, "tries")[2].startswith("operator: olive, ")
    assert words(shown, "[role=status]") == ["Saved the change to tries."]

    back = press(olive, shown, "Use the default for tries")
    assert back.status_code == 303
    assert row(page(olive, path), "tries")[1:3] == ["6", "default"]


def test_a_dataset_no_longer_in_the_code_shows_its_settings_and_changes_none(
    site: Site, orders: Ledger, olive: TestClient
):
    path = f"{path_of(orders)}/settings"
    read_before = page(olive, f"{path}?edit=tries")
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [orders.dataset_id])

    assert row(page(olive, path), "tries") == ["tries", "6", "default", ""]
    assert press(olive, read_before, "Save", value="8").status_code == 404


def test_every_setting_of_a_dataset_that_declares_a_comparison_can_be_changed(site: Site, olive: TestClient):
    catalog = a_pushed_catalog(site.store, site.context, polled_with="compare", schedule="every 1m")

    shown = page(olive, f"/data/{catalog.dataset}/settings")

    assert len(links(shown, "td.changes a")) == len(shown.select("tbody tr")) == len(data_views.EDITABLE)


def test_a_dataset_that_declares_no_comparison_offers_no_edit_of_its_schedule(orders: Ledger, olive: TestClient):
    shown = page(olive, f"{path_of(orders)}/settings?edit=full-comparison-schedule")

    assert (row(shown, "full-comparison-schedule"), shown.select("#edit-value")) == (
        ["full-comparison-schedule", "none", "default", ""],
        [],
    )


def test_a_comparisons_schedule_left_by_an_operator_on_a_dataset_that_no_longer_declares_one_is_cleared(
    site: Site, olive: TestClient
):
    catalog = a_pushed_catalog(site.store, site.context, polled_with="compare", schedule="every 1m")
    operator = site.as_role(Role.OPERATOR)
    set_setting(site.store, operator, catalog.dataset, "full-comparison-schedule", "0 3 * * *", protected=False)
    with psycopg.connect(site.url) as connection:  # as a later version of its code without compare= says
        connection.execute(
            "UPDATE fcon.catalog_definition SET definition = definition - 'compare' #- '{settings,full-comparison-schedule}'"
            " WHERE entry_id = (SELECT id FROM fcon.catalog_entry WHERE name = %s)",
            [catalog.dataset],
        )
    path = f"/data/{catalog.dataset}/settings"

    cleared = press(olive, page(olive, path), "Use the default for full-comparison-schedule")

    assert (cleared.status_code, row(page(olive, path), "full-comparison-schedule")[1:3]) == (303, ["none", "default"])


def test_a_change_from_a_page_read_before_anothers_is_refused(site: Site, orders: Ledger, olive: TestClient):
    path = f"{path_of(orders)}/settings"
    shown = page(olive, f"{path}?edit=tries")
    set_setting(site.store, site.as_role(Role.OPERATOR), name_of(orders), "tries", "10", protected=False)

    refused = press(olive, shown, "Save", value="8")

    assert alert_of(refused) == (409, "Someone else changed the tries since it was read: here it is as it is now.")
    assert row(soup(refused.text), "tries")[1] == "10 The default: 6"


def test_a_value_that_is_not_one_is_refused_and_typed_again(orders: Ledger, olive: TestClient):
    refused = press(olive, page(olive, f"{path_of(orders)}/settings?edit=tries"), "Save", value="lots")

    assert alert_of(refused)[0] == 400
    [field] = soup(refused.text).select("#edit-value")
    assert field["value"] == "lots"


def test_a_comparisons_schedule_on_a_dataset_that_declares_none_is_refused_saying_what_to_do(
    orders: Ledger, olive: TestClient
):
    path = f"{path_of(orders)}/settings"
    change = {"change": "set", "value": "0 3 * * *", "version": "0", "csrf_token": csrf_of(page(olive, path))}

    refused = olive.post(f"{path}/full-comparison-schedule", data=change)

    why = f"The dataset {name_of(orders)} declares no full comparison: its code gives no compare=Compare(schedule=...)."
    fix = "Give the dataset compare=Compare(schedule=...) in its code; a pushed dataset takes its flow's schedule."
    assert alert_of(refused) == (409, f"{why} {fix}")


def test_a_protected_environment_asks_for_a_reason(site: Site, orders: Ledger):
    path = f"{path_of(orders)}/settings"
    with signed_in(site, protected=True) as olive:
        shown = page(olive, f"{path}?edit=tries")
        assert press(olive, shown, "Save", value="8").status_code == 400
        assert press(olive, shown, "Save", value="8", reason="slow shop").status_code == 303
    assert "slow shop" in [each[2] for each in site.audited("fcon.operator_setting")]


# -- what is not there -------------------------------------------------------------------------


def test_an_address_that_names_nothing_is_not_found(orders: Ledger, olive: TestClient):
    orders.read_in(an_order(1001))
    data, flow = path_of(orders), f"/data/{name_of(orders)}-copy"
    token = csrf_of(page(olive, data))
    change = {"change": "set", "value": "9", "version": "0", "csrf_token": token}

    for path in (
        "/data/shop.nothing",
        "/data/shop.nothing/settings",
        "/data/shop.nothing/record?key=1",
        flow,
        f"{flow}/settings",
        f"{data}/slices/7",
        f"{data}/slices/{uuid4()}",
        f"{data}/slices/{uuid4()}/compare?from=0&to=1",
        f"{data}/slices/{uuid4()}/compare?from=0&to=0",
        f"{data}/record?key=1001&start=9~{uuid4()}",
    ):
        assert olive.get(path).status_code == 404, path
    for path in (f"{data}/settings/schedule", "/data/shop.nothing/settings/tries", f"{flow}/settings/tries"):
        assert olive.post(path, data=change).status_code == 404, path


def test_another_tenants_dataset_and_slice_are_not_found(site: Site, orders: Ledger, vera: TestClient):
    stranger = replace(site.context, tenant_id="test-another")
    with site.store.transaction(stranger) as tx:
        tx.insert(TENANT, {"kind": "production"})
    dataset_id, routes = a_catalog(site.store, stranger, {"warehouse": {}})
    theirs = Ledger(site.store, stranger, dataset_id, routes["warehouse"])
    theirs.read_in(an_order(1001))

    assert words(page(vera, "/data"), "tbody th") == [name_of(orders)]
    their_slice = slice_id_of(theirs)
    for path in (
        path_of(theirs),
        f"{path_of(theirs)}/settings",
        f"{path_of(theirs)}/record?key=1001",
        slice_path(theirs),
        f"{slice_path(theirs)}/compare?from=0&to=1",
        f"{path_of(orders)}/slices/{their_slice}",
    ):
        assert vera.get(path).status_code == 404, path


def test_an_address_with_a_nul_names_nothing(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))

    for path in ("/data/x%00", "/data/x%00/record?key=1", "/data/x%00/settings", f"{path_of(orders)}/slices/%00"):
        assert vera.get(path).status_code == 404, path
    assert vera.get(f"{path_of(orders)}/record?key=%00").status_code == 404


def test_keys_of_unprintable_characters_are_paged_through_and_opened(
    orders: Ledger, vera: TestClient, monkeypatch: pytest.MonkeyPatch
):
    keys = ["10\t01", "10\n02", "10\u200b03"]
    orders.read_in(*(an_order(1001) | {"order_id": key} for key in keys))
    monkeypatch.setattr(comparing, "PAGE", 1)
    compared: str | None = f"{slice_path(orders)}/compare?from=0&to=1"
    opened: list[int] = []

    while compared is not None:
        shown = page(vera, compared)
        opened += [vera.get(each).status_code for each in links(shown, "main a") if "/record?key=" in each]
        compared = next((str(each["href"]) for each in shown.select(".paging a") if each.text == "Next"), None)

    assert opened == [200] * len(keys)


def test_a_slice_named_by_a_personal_field_is_named_without_it(
    site: Site, vera: TestClient, monkeypatch: pytest.MonkeyPatch
):
    scheme = Scheme((Field("customer", "value", "customer"), Field("store", "value", "store")))
    definition = {
        "key": "order_id",
        "partition": [vars(each) for each in scheme.fields],
        "time_zone": "UTC",
        "personal": ["customer"],
    }
    monkeypatch.setattr(server_kit, "DATASET_DEFINITION", definition)
    dataset_id, routes = a_catalog(site.store, site.context, {"warehouse": {}})
    ledger = Ledger(site.store, site.context, dataset_id, routes["warehouse"])
    dataset = Dataset(dataset_id, "order_id", scheme)
    for amount in ("1.00", "2.00", "3.00"):
        read = start_read(site.store, site.context, dataset, None, ReadSettings())
        read.add([{**an_order(1001, amount=amount), "customer": "Asha Rao", "store": "7"}])
        read.seal()
    path = path_of(ledger)
    [slice_at] = [each for each in links(page(vera, path), "tbody a")]
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.version SET state = 'expired' WHERE number = 1")

    addresses = (path, slice_at, f"{slice_at}/compare?from=2&to=3", f"{path}/record?key=1001", "/search?q=1001")
    shown = [vera.get(each).text for each in addresses]

    assert [("Asha" in each, "****" in each) for each in shown] == [(False, True)] * len(addresses)
    assert "can&#39;t be compared: some of their records are no longer kept." in shown[2]


def test_a_query_that_does_not_read_back_starts_from_the_first(orders: Ledger, vera: TestClient):
    orders.read_in(an_order(1001))

    assert words(page(vera, f"{path_of(orders)}?after=x"), SLICES) == ["18 Oct 2026"]
    assert words(page(vera, f"{slice_path(orders)}?before=x"), "tbody th") == ["1"]
    assert row(page(vera, f"{path_of(orders)}/record?key=1001&start=x"), "1")
    assert words(page(vera, "/data?after=%00"), "tbody th") == [name_of(orders)]
    assert words(page(vera, f"{slice_path(orders)}/compare?from=0&to=1&after=%00"), "tbody th")


def test_a_list_asked_for_past_its_end_says_so_and_leads_back(vera: TestClient, orders: Ledger):
    shown = page(vera, "/data?after=zzz")

    assert "No dataset comes after zzz." in words(shown, "main p")
    assert len(shown.select(".paging a")) == 1


def test_an_operator_sees_how_far_a_record_is_tried_again(orders: Ledger, vera: TestClient, olive: TestClient):
    try_again(orders, orders.seal(an_order(1002)), "timed out")
    address, route = f"{path_of(orders)}/record?key=1002", name_of(orders, orders.route_id)

    seen, known = page(vera, address), page(olive, address)

    assert row(seen, route)[3] == "retrying"
    assert row(known, route)[3].startswith("retrying Retrying: try 1 of 6, last error: timed out, next try at ")
