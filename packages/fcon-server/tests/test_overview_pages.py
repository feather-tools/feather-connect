"""The pages under Overview through the whole app, signed in (dashboard-pages, design decisions 1, 6 and 9).

The overview's records today and what needs a look; the flow picture, whole, of one flow and on
the flow's own page; the record counts of a period; readiness; the budgets; the search from every
page. Names lead only where the role may go, a name's markup is printed as text, another tenant's
work never shows, and an address keeps what the page is narrowed to.
"""

from collections.abc import Iterator
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from overview_kit import DAY, Shop, a_period, a_shop, declare
from pages_kit import Site, a_site, page, row, signed_in, words

from fcon_server.events.periods import PAGE
from fcon_server.store.context import Context
from fcon_server.store.tables import TENANT

pytestmark = pytest.mark.database

MARKUP = "<b>orders</b>"
SET_ASIDE = "Records set aside, as they were read or sent"


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def shop(site: Site) -> Shop:
    return a_shop(site.store, site.context)


@pytest.fixture
def olive(site: Site, shop: Shop) -> Iterator[TestClient]:
    """An operator, signed in, of a site with the shop's flows."""
    with signed_in(site) as client:
        yield client


@pytest.fixture
def vera(site: Site, shop: Shop) -> Iterator[TestClient]:
    """A viewer, signed in, of a site with the shop's flows."""
    with signed_in(site, "vera") as client:
        yield client


@pytest.fixture
def nothing(site: Site) -> Iterator[TestClient]:
    """An operator, signed in, of a site with nothing in it, while another tenant has the shop's flows."""
    other = Context("another-tenant", "system:test", "test-other")
    with site.store.transaction(other) as tx:
        tx.insert(TENANT, {"kind": "production"})
    a_shop(site.store, other)
    with signed_in(site) as client:
        yield client


def links(shown: BeautifulSoup, within: str) -> dict[str, str]:
    """Each link's text and address, within the selector's element."""
    return {" ".join(each.get_text(" ", strip=True).split()): str(each["href"]) for each in shown.select(f"{within} a")}


def boxes(shown: BeautifulSoup) -> dict[str, tuple[str, str | None]]:
    """Each box drawn, by its whole name: its class of colour, and where it leads."""
    found: dict[str, tuple[str, str | None]] = {}
    for title in shown.select(".picture title"):
        drawn = title.parent
        assert drawn is not None
        box = drawn.select_one("rect")
        assert box is not None
        style = " ".join(set(box["class"]) - {"box"})
        found[title.get_text()] = (style, str(drawn["href"]) if drawn.name == "a" else None)
    return found


# -- the overview ------------------------------------------------------------------------------


def test_the_overview_counts_todays_records_and_what_needs_a_look(olive: TestClient):
    shown = page(olive, "/")

    assert words(shown, "[data-tile^=records-] .tile-value") == ["3", "2", "1", "3", "0"]
    assert row(shown, SET_ASIDE) == [SET_ASIDE, "1"]
    assert row(shown, "Flows waiting for their data")[1] == "1"
    look = links(shown, "section[aria-labelledby=needs-a-look]")
    assert look[SET_ASIDE] == look["Deliveries failed"] == "/routes"
    assert look["Flows waiting for their data"] == "/readiness"


def test_the_overviews_tables_are_captioned_and_tell_holds_from_whole_deliveries(olive: TestClient):
    shown = page(olive, "/")

    assert words(shown, "caption") == ["Needs a look", "Waiting work"]
    assert (row(shown, "Holds waiting for a person")[1], row(shown, "Whole deliveries on hold")[1]) == ("0", "0")


def test_a_viewers_overview_leads_only_where_they_may_go(vera: TestClient):
    shown = page(vera, "/")

    assert links(shown, "section[aria-labelledby=needs-a-look]") == {"Flows waiting for their data": "/readiness"}


def test_every_page_under_overview_has_its_tabs(vera: TestClient):
    for path in ("/", "/flow-picture", "/record-counts", "/readiness", "/budgets", "/search"):
        assert links(page(vera, path), ".tabs") == {
            "Overview": "/",
            "Flow picture": "/flow-picture",
            "Record counts": "/record-counts",
            "Readiness": "/readiness",
            "Budgets": "/budgets",
        }


# -- the flow picture --------------------------------------------------------------------------


def test_the_picture_leads_to_each_page_and_shows_open_work(olive: TestClient):
    drawn = boxes(page(olive, "/flow-picture"))

    assert drawn["shop.warehouse: on, 1 set aside"] == ("is-busy", "/routes/shop.warehouse")
    assert drawn["shop.orders-to-warehouse: on"] == ("is-plain", "/flows/shop.orders-to-warehouse")
    assert drawn["shop.orders: dataset"] == ("is-plain", "/data/shop.orders")
    assert drawn["CsvFolder: connector"] == ("is-plain", None)
    assert drawn["shop.report-folder: on, 1 waiting"][1] == "/routes/shop.report-folder"


def test_the_pictures_table_holds_the_same_boxes_and_links(olive: TestClient):
    shown = page(olive, "/flow-picture")

    drawn = {name.partition(":")[0]: href or "" for name, (_, href) in boxes(shown).items()}
    listed = {
        cells[1].get_text(strip=True): cells[1]
        for cells in (each.select("td, th") for each in shown.select(".as-table tbody tr"))
    }
    addresses = {name: str(cell.a["href"]) if cell.a else "" for name, cell in listed.items()}
    assert addresses == drawn


def test_a_viewers_picture_leads_to_the_datasets_alone(vera: TestClient):
    drawn = boxes(page(vera, "/flow-picture"))

    assert {href for _, href in drawn.values() if href} == {"/data/shop.orders", "/data/shop.order-lines"}
    assert "shop.warehouse: on, 1 set aside" in drawn


def test_the_picture_is_coloured_by_the_stylesheet_alone(olive: TestClient):
    shown = page(olive, "/flow-picture")

    assert not shown.select("main [style], main style, main script, svg [fill], svg [stroke]")
    assert "script-src 'self'" in olive.get("/flow-picture").headers["content-security-policy"]


def test_one_flow_is_drawn_and_the_address_keeps_it(olive: TestClient):
    shown = page(olive, "/flow-picture?flow=shop.daily-report")

    assert "shop.daily-report: on" in boxes(shown)
    assert "shop.warehouse: on, 1 set aside" not in boxes(shown)
    assert words(shown, "#flow-filter option[selected]") == ["shop.daily-report"]
    assert "shop.daily-report" in str(shown.select_one("form.reload, form[action='/flow-picture']"))


def test_a_flows_page_draws_that_flow(olive: TestClient):
    drawn = boxes(page(olive, "/flows/shop.orders-to-warehouse"))

    assert "shop.warehouse: on, 1 set aside" in drawn
    assert "shop.daily-report: on" not in drawn


def test_a_picture_of_no_flow_says_why(olive: TestClient):
    assert "The code declares no flow gone." in words(page(olive, "/flow-picture?flow=gone"), "main p")
    assert page(olive, "/flow-picture?flow=a%00b")


def test_a_names_markup_is_printed_as_text(site: Site, olive: TestClient):
    declare(site.store, site.context, "odd", {("flow", MARKUP): {}, ("dataset", f"{MARKUP}-data"): {}})

    for path in ("/flow-picture", "/record-counts", f"/search?q={MARKUP}", f"/readiness?flow={MARKUP}", "/budgets"):
        assert MARKUP not in olive.get(path).text, path
    assert f"{MARKUP}: off" in boxes(page(olive, "/flow-picture"))


# -- the record counts -------------------------------------------------------------------------


def test_todays_records_by_flow_dataset_and_route(olive: TestClient):
    shown = page(olive, "/record-counts")

    assert row(shown, "shop.orders-to-warehouse") == ["shop.orders-to-warehouse", *"300021130"]
    assert row(shown, "shop.orders") == ["shop.orders", *"30000"]
    assert row(shown, "shop.warehouse") == ["shop.warehouse", "shop.orders", *"201100"]
    assert row(shown, "shop.report-folder") == ["shop.report-folder", "shop.orders", *"000030"]
    assert words(shown, "tr.total")[0] == "All 3 0 0 0 2 1 1 3 0"
    both = "A dataset that more than one flow reads is in each flow's row, and once in All."
    assert both in words(shown, "main p")
    assert both not in words(page(olive, "/record-counts?flow=shop.daily-report"), "main p")


def test_a_days_counts_keep_the_day_in_the_address(vera: TestClient):
    shown = page(vera, "/record-counts?period=day&day=2026-10-18")

    assert words(shown, "#period-filter option[selected]") == ["the day"]
    assert [each["value"] for each in shown.select("#day-filter")] == ["2026-10-18"]
    assert row(shown, "shop.orders") == ["shop.orders", *"00000"]
    assert "2026-10-18" in words(shown, "#counted-span")[0]


@pytest.mark.parametrize("day", ["", "&day=", "&day=yesterday"])
def test_a_day_not_chosen_says_that_today_is_shown(vera: TestClient, day: str):
    shown = page(vera, f"/record-counts?period=day{day}")

    assert words(shown, "main .alert") == ["No day was chosen, so this is today."]
    assert row(shown, "shop.orders") == ["shop.orders", *"30000"]


@pytest.mark.parametrize(
    ("path", "says"),
    [
        ("/record-counts", "The code declares no flow shop.nope."),
        ("/flow-picture", "The code declares no flow shop.nope."),
        ("/readiness", "No flow shop.nope waits for its data."),
    ],
)
def test_a_flow_the_code_does_not_declare_is_said_so(vera: TestClient, path: str, says: str):
    shown = page(vera, f"{path}?flow=shop.nope")

    assert says in words(shown, "main p")
    assert not shown.select("main table")


@pytest.mark.parametrize("path", ["/record-counts?flow=", "/readiness?flow=", "/flow-picture?flow=", "/search?q="])
def test_an_address_no_name_can_have_shows_the_page_as_it_opens(vera: TestClient, path: str):
    opened, asked = page(vera, path), page(vera, f"{path}a%00b")
    for each in (opened, asked):  # today's span ends now: two looks a minute apart differ there alone
        for span in each.select("#counted-span"):
            span.decompose()

    assert words(asked, "main") == words(opened, "main")


def test_a_viewers_counts_lead_to_the_datasets_alone(vera: TestClient):
    assert links(page(vera, "/record-counts"), ".values") == {
        "shop.orders": "/data/shop.orders",
        "shop.order-lines": "/data/shop.order-lines",
    }


def test_a_dataset_the_code_no_longer_declares_is_named_and_leads_nowhere(site: Site, olive: TestClient):
    with site.store.transaction(site.context) as tx:
        tx.execute(
            "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s AND name = 'shop.orders'"
        )

    shown = page(olive, "/record-counts")

    assert row(shown, "shop.orders") == ["shop.orders", *"30000"]
    assert "/data/shop.orders" not in [each["href"] for each in shown.select("tbody th a")]


# -- readiness ---------------------------------------------------------------------------------


def test_the_days_a_flow_waits_for_and_why(vera: TestClient):
    shown = page(vera, "/readiness")

    flow, starts_at, _split, state, waits_for, _run = row(shown, "shop.daily-report")
    assert (flow, state, waits_for) == ("shop.daily-report", "waiting", "shop.order-lines")
    assert "2026-10-18" in starts_at
    assert words(shown, "#flow-filter option") == ["All flows", "shop.daily-report"]


def test_older_periods_are_a_page_on_and_the_address_keeps_the_flow(site: Site, shop: Shop, olive: TestClient):
    for number in range(1, PAGE + 1):
        a_period(site.store, site.context, shop.report_id, DAY + timedelta(days=number))

    newest = page(olive, "/readiness?flow=shop.daily-report")
    older = page(olive, links(newest, ".paging")["Older periods"])

    assert (len(newest.select("#periods tbody tr")), len(older.select("#periods tbody tr"))) == (PAGE, 1)
    assert links(older, ".paging") == {"Newest periods": "/readiness?flow=shop.daily-report"}


# -- the budgets -------------------------------------------------------------------------------


def test_a_budget_used_up_and_the_work_waiting_for_it(vera: TestClient):
    cells = row(page(vera, "/budgets"), "shop-api")

    assert cells[1:3] == ["shop", "100 a day"]
    assert cells[4] == "100 of 100 today"
    assert cells[5]
    assert cells[6:] == ["shop.order-lines shop.orders", "1"]


def test_a_budgets_connection_opens_for_an_operator(olive: TestClient, site: Site):
    assert links(page(olive, "/budgets"), "#budgets")["shop"] == "/connections/shop"
    with signed_in(site, "vera") as vera:
        assert "shop" not in links(page(vera, "/budgets"), "#budgets")


# -- the search --------------------------------------------------------------------------------


def test_every_page_searches_from_its_header(vera: TestClient):
    shown = page(vera, "/budgets")

    form = shown.select_one("header form[action='/search']")
    assert form is not None
    assert form.select_one("input[name=q]") is not None


def test_an_order_is_found_by_its_number_and_leads_to_its_history(vera: TestClient):
    shown = page(vera, "/search?q=1002")

    assert links(shown, "#found-records") == {
        "1002": "/data/shop.orders/record?key=1002",
        "shop.orders": "/data/shop.orders",
    }
    assert row(shown, "1002")[2:] == ["18 Oct 2026", "present, version 1"]


def test_names_are_found_with_their_pages(olive: TestClient):
    assert links(page(olive, "/search?q=ware"), "#found-names") == {
        "shop.orders-to-warehouse": "/flows/shop.orders-to-warehouse",
        "shop.warehouse": "/routes/shop.warehouse",
        "warehouse": "/connections/warehouse",
    }


def test_a_viewers_search_finds_no_route(vera: TestClient):
    shown = page(vera, "/search?q=ware")

    assert not shown.select("#found-names")
    assert words(shown, "main p") == ["Nothing you may open is named “ware”, and no record has exactly this key."]


# -- nothing of another tenant's ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "says"),
    [
        ("/flow-picture", "No flow yet."),
        ("/readiness", "No flow waits for its data"),
        ("/budgets", "No budget yet."),
        ("/search?q=1002", "Nothing you may open is named"),
        ("/search?q=shop", "Nothing you may open is named"),
    ],
)
def test_another_tenants_work_never_shows(nothing: TestClient, path: str, says: str):
    shown = page(nothing, path)

    assert any(each.startswith(says) for each in words(shown, "main p"))
    assert "shop." not in str(shown.main)


def test_another_tenants_records_are_not_counted(nothing: TestClient):
    assert words(page(nothing, "/record-counts"), "tr.total")[0] == "All 0 0 0 0 0 0 0 0 0"
