"""Tests of the control page (fcon_simulator.pages, design decision 4), parsed as HTML.

What a person sees and does on it, checked against what the acceptance suite's page objects
(acceptance-tests/pages/simulator_control_page.py and the ERP 1 and POS 1 ones) look for: the
summary strip, a card per system labelled by its title, its pills and address, the mode switch,
its tabs (links, the shown one marked, kept in the address), each tab's tables and forms, the
forms that post to /control/... and answer with the page on the same tabs, the parts that
refresh themselves, and no inline script or style. Most run on the shop (shop_system.py); the
tabs and words of ERP 1 and POS 1 are checked on them.
"""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import httpx2 as httpx
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.api_docs import api_calls, short_path
from fcon_simulator.app import build_app
from fcon_simulator.erp import system as erp_system
from fcon_simulator.pos import system as pos_system
from fcon_simulator.system import SimulatedSystem
from fcon_simulator.tables import row_id, time_taken

BASE_URL = "http://127.0.0.1:8131"  # where a person reaches the simulator
SHOP_TABS = ["Products", "Orders", "Received", "Sent", "Flaky", "API"]
DESCRIPTION = {
    "openapi": "3.1.0",
    "info": {"title": "Shop", "version": "1"},
    "paths": {
        "/products": {"get": {"summary": "Every product"}},
        "/orders/{code}": {"put": {"summary": "Take an order"}},
    },
    "webhooks": {"order.taken": {"post": {"summary": "Says an order was taken"}}},
}


@pytest.fixture
def client(shop: SimulatedSystem, clock: Clock) -> Iterator[TestClient]:
    with TestClient(build_app([shop], clock=clock), base_url=BASE_URL, follow_redirects=False) as client:
        yield client


@pytest.fixture
def described(shop: SimulatedSystem, tmp_path: Path) -> SimulatedSystem:
    """The shop with a description of its API, as a system's module ships it."""
    document = tmp_path / "openapi.json"
    document.write_text(json.dumps(DESCRIPTION), encoding="utf-8")
    return replace(shop, api_description=document)


@pytest.fixture
def two(described: SimulatedSystem, clock: Clock) -> Iterator[TestClient]:
    """The shop, described, and ERP 1 side by side."""
    app = build_app([described, erp_system()], clock=clock)
    with TestClient(app, base_url=BASE_URL, follow_redirects=False) as client:
        yield client


def page(client: TestClient, path: str = "/") -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200
    return BeautifulSoup(answer.text, "html.parser")


def soup_of(answer: httpx.Response) -> BeautifulSoup:
    return BeautifulSoup(answer.text, "html.parser")


def card(soup: BeautifulSoup, title: str = "Shop") -> Tag:
    for candidate in soup.find_all("section"):
        heading = soup.find(id=candidate["aria-labelledby"])
        if heading is not None and heading.get_text(strip=True) == title:
            return candidate
    raise AssertionError(f"no card labelled {title!r}")


def panel(client: TestClient, query: str = "?shop=flaky", title: str = "Shop") -> Tag:
    """What the tab a card shows holds, on the page at `/` + `query`."""
    found = card(page(client, "/" + query), title).find("div", class_="panel")
    assert isinstance(found, Tag)
    return found


def part(within: Tag, tag: str, class_name: str) -> Tag:
    found = within.find(tag, class_=class_name)
    assert isinstance(found, Tag), f"no {tag} of class {class_name}"
    return found


def table(within: Tag, caption: str) -> Tag:
    for candidate in within.find_all("table"):
        if candidate.caption is not None and candidate.caption.get_text(strip=True) == caption:
            return candidate
    raise AssertionError(f"no table captioned {caption!r}")


def headers(of: Tag) -> list[str]:
    return [cell.get_text(strip=True) for cell in of.find_all("th")]


def rows(of: Tag) -> list[list[str]]:
    return [[cell.get_text(" ", strip=True) for cell in row.find_all("td")] for row in of.find_all("tr") if row.td]


def row_named(of: Tag, name: str) -> Tag:
    for row in of.find_all("tr"):
        if any(cell.get_text(strip=True) == name for cell in row.find_all("td")):
            return row
    raise AssertionError(f"no row with {name!r}")


def named(within: Tag, tag: str, name: str) -> Tag:
    """The `tag` whose text holds `name`, ignoring case: how the acceptance page objects find a control."""
    for element in within.find_all(tag):
        if name.lower() in element.get_text(" ", strip=True).lower():
            return element
    raise AssertionError(f"no {tag} named {name!r}")


def labelled(within: Tag, label: str) -> Tag:
    for element in within.find_all(["input", "select"]):
        if element.get("aria-label") == label:
            return element
    for tag in within.find_all("label"):
        if tag.get_text(strip=True) == label:
            found = within.find(id=tag["for"])
            assert isinstance(found, Tag)
            return found
    raise AssertionError(f"no field labelled {label!r}")


def form(within: Tag, action: str) -> Tag:
    found = within.find("form", action=action)
    assert isinstance(found, Tag), f"no form posting to {action}"
    return found


def hidden_value(within: Tag, name: str) -> str:
    found = within.find("input", attrs={"type": "hidden", "name": name})
    assert isinstance(found, Tag)
    return str(found["value"])


def tabs(of: Tag) -> list[tuple[str, str, bool]]:
    """Each tab of a card: what it reads, where it leads, whether it is the one shown."""
    links = part(of, "nav", "tabs").find_all("a")
    return [(link.get_text(" ", strip=True), str(link["href"]), link.get("aria-current") == "page") for link in links]


def tab_hrefs(of: Tag) -> dict[str, str]:
    return {label.split(" ")[0]: href for label, href, _current in tabs(of)}


def shown_tab(of: Tag) -> str:
    return next(label for label, _href, current in tabs(of) if current)


def text(of: Tag) -> str:
    return " ".join(of.get_text().split())


# -- the page as a whole ----------------------------------------------------------


def test_the_page_is_titled_feather_connect_simulator(client: TestClient):
    soup = page(client)

    assert soup.title is not None and soup.title.get_text() == "Feather Connect simulator"
    assert soup.h1 is not None and soup.h1.get_text(strip=True) == "Feather Connect simulator"


@pytest.mark.parametrize("tab", ["products", "orders", "received", "sent", "flaky", "api"])
def test_no_tab_runs_an_inline_script_or_style(client: TestClient, tab: str):
    soup = page(client, f"/?shop={tab}")

    assert [script.get("src") for script in soup.find_all("script")] == ["/static/htmx-2.0.11.min.js"]
    assert soup.find_all("style") == []
    assert soup.find_all(style=True) == []
    assert [link["href"] for link in soup.find_all("link", rel="stylesheet")] == ["/static/simulator.css"]


def test_the_page_turns_off_htmx_indicator_styles(client: TestClient):
    meta = page(client).find("meta", attrs={"name": "htmx-config"})

    assert isinstance(meta, Tag) and meta["content"] == '{"includeIndicatorStyles": false}'


def test_the_page_carries_the_content_policy(client: TestClient):
    assert "script-src 'self'" in client.get("/").headers["content-security-policy"]


@pytest.mark.parametrize(
    "path", ["/?edit=shop.products.P-1", "/?shop=flaky", "/?shop=received", "/?shop=api", "/?erp-1=flaky"]
)
def test_every_id_on_the_page_is_its_own(two: TestClient, path: str):
    ids = [tag["id"] for tag in page(two, path).find_all(id=True)]

    assert len(ids) == len(set(ids))


def test_every_id_stays_its_own_and_safe_whatever_the_keys(client: TestClient):
    for code in ("price", "K/1", "K-1", "K_2f_1", "Kö 1"):
        client.post("/control/shop/entries/products", data={"code": code, "name": f"Product {code}", "price": "1"})

    ids = [str(tag["id"]) for tag in page(client, "/?edit=shop.products.P-1").find_all(id=True)]

    assert len(ids) == len(set(ids))
    assert [one for one in ids if not re.fullmatch(r"[A-Za-z0-9_-]+", one)] == []


@pytest.mark.parametrize("path", ["/", "/?shop=orders", "/?shop=received", "/?shop=api"])
def test_every_table_scrolls_sideways_in_a_region_a_keyboard_reaches(two: TestClient, path: str):
    soup = page(two, path)

    for each in soup.find_all("table"):
        box = each.parent
        assert isinstance(box, Tag) and each.caption is not None
        assert box.name == "div" and box.get("class") == ["table-scroll"] and box.get("id")
        assert (box.get("tabindex"), box.get("role")) == ("0", "region")
        assert box.get("aria-label") == each.caption.get_text(strip=True)


def test_the_stylesheet_lets_cards_sit_side_by_side_and_tables_scroll(client: TestClient):
    css = client.get("/static/simulator.css").text

    assert ".cards {\n  display: flex;\n  flex-wrap: wrap;" in css
    assert ".card {\n  flex: 1 1 35rem;\n  min-width: 0;" in css
    assert ".table-scroll {\n  overflow-x: auto;" in css


def test_the_stylesheet_shows_where_the_focus_is(client: TestClient):
    css = client.get("/static/simulator.css").text

    assert "a:focus-visible {\n  outline: 2px solid var(--focus);" in css


@pytest.mark.parametrize(
    "path", ["/?edit=shop.products.P-1", "/?shop=flaky", "/?erp-1=flaky&shop=api", "/?shop=orders"]
)
def test_every_field_on_the_page_has_a_label(two: TestClient, path: str):
    soup = page(two, path)
    label_targets = {str(tag["for"]) for tag in soup.find_all("label")}

    unlabelled = [
        field
        for field in soup.find_all(["input", "select"])
        if field.get("type") != "hidden" and field.get("aria-label") is None and field.get("id") not in label_targets
    ]
    assert unlabelled == []


@pytest.mark.parametrize(
    ("path", "kind"),
    [("/static/simulator.css", "text/css"), ("/static/htmx-2.0.11.min.js", "text/javascript")],
)
def test_the_page_static_files_are_served(client: TestClient, path: str, kind: str):
    answer = client.get(path)

    assert (answer.status_code, answer.headers["content-type"].split(";")[0]) == (200, kind)


# -- the summary strip, and a card's head ---------------------------------------------


def test_the_summary_strip_has_a_chip_per_system_leading_to_its_card(two: TestClient):
    soup = page(two)

    chips = [(text(link), link["href"]) for link in part(soup, "nav", "strip").find_all("a")]

    assert chips == [("Shop · Manual · Flaky off", "#shop"), ("ERP 1 · Manual · Flaky off", "#erp-1")]
    assert [section["id"] for section in soup.find_all("section", class_="card")] == ["shop", "erp-1"]


def test_a_chip_says_the_mode_and_how_many_failure_scenarios_are_on(client: TestClient):
    client.put("/api/systems/shop/scenarios/failed-call", json={"on": True})
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600})

    assert text(part(page(client), "nav", "strip")) == "Shop · Automatic · Flaky 1 on"


def test_a_card_head_shows_the_title_the_mode_and_whether_it_fails_on_purpose(client: TestClient):
    head = part(card(page(client)), "div", "card-head")

    pills = [(pill.get_text(strip=True), pill["class"]) for pill in head.find_all("span", class_="pill")]

    assert pills == [("Manual", ["pill", "manual"]), ("Flaky: off", ["pill", "calm"])]


def test_the_pills_turn_with_automatic_mode_and_scenarios_on(client: TestClient):
    client.put("/api/systems/shop/scenarios/failed-call", json={"on": True})
    client.put("/api/systems/shop/scenarios/slow-call", json={"on": True})
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600})

    head = part(card(page(client)), "div", "card-head")

    assert [pill["class"][1] for pill in head.find_all("span", class_="pill")] == ["automatic", "flaky"]
    assert text(head) == "Shop Automatic Flaky: 2 on"


def test_with_flaky_calls_off_the_pill_says_off_though_scenarios_are_set(client: TestClient):
    client.put("/api/systems/shop/scenarios/failed-call", json={"on": True})
    client.put("/api/systems/shop/flaky", json={"on": False})

    assert "Flaky: off" in text(part(card(page(client)), "div", "card-head"))


def test_a_card_shows_its_full_address(client: TestClient):
    assert "http://127.0.0.1:8131/systems/shop/" in card(page(client)).get_text()


# -- the controls bar: the mode switch, the mix, reset ------------------------------------


def controls(client: TestClient) -> Tag:
    return part(card(page(client)), "div", "controls")


def test_the_mode_switch_is_a_button_that_puts_the_system_in_the_other_mode(client: TestClient):
    bar = controls(client)

    switch = bar.find("button", role="switch")
    mode = form(bar, "/control/shop/mode")

    assert isinstance(switch, Tag) and switch.find_parent("form") is mode
    assert (switch["aria-checked"], switch.get_text(strip=True)) == ("false", "Automatic mode")
    assert hidden_value(mode, "mode") == "automatic"
    assert bar.find("form", action="/control/shop/mix") is None


def test_switching_to_automatic_mode_answers_with_the_page_showing_the_mix(client: TestClient):
    answer = client.post("/control/shop/mode", data={"mode": "automatic"})

    bar = controls(client)
    switch = bar.find("button", role="switch")
    mix = form(bar, "/control/shop/mix")
    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert isinstance(switch, Tag) and switch["aria-checked"] == "true"
    assert hidden_value(bar, "mode") == "manual"
    labels = ("Every (seconds)", "Adds", "Changes", "Deletes")
    assert [labelled(mix, label)["value"] for label in labels] == ["5", "1", "1", "0"]
    assert [labelled(mix, label).get("inputmode") for label in labels] == ["decimal", "numeric", "numeric", "numeric"]


def test_the_mix_set_keeps_the_system_in_automatic_mode(client: TestClient):
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600})

    answer = client.post("/control/shop/mix", data={"interval_seconds": "60", "adds": "3"})

    state = client.get("/api/systems/shop").json()
    assert answer.status_code == 303
    assert (state["mode"], state["automatic"]["interval_seconds"], state["automatic"]["adds"]) == (
        "automatic",
        60.0,
        3,
    )


def test_switching_back_to_manual_mode_keeps_the_mix(client: TestClient):
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600, "adds": 4})

    client.post("/control/shop/mode", data={"mode": "manual"})

    state = client.get("/api/systems/shop").json()
    assert (state["mode"], state["automatic"]["adds"]) == ("manual", 4)


def test_a_mix_refused_shows_the_problem_in_the_controls_bar(client: TestClient):
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600})

    answer = client.post("/control/shop/mix", data={"interval_seconds": "0"})

    bar = part(card(soup_of(answer)), "div", "controls")
    assert answer.status_code == 400
    assert "The interval must be from 0.1 to 3600 seconds" in bar.get_text()
    assert labelled(bar, "Every (seconds)")["value"] == "0"


def test_reset_brings_back_the_starting_set(client: TestClient):
    client.post("/control/shop/delete/products/P-1")

    answer = client.post("/control/shop/reset")

    assert answer.status_code == 303
    assert "Kettle" in table(card(page(client)), "Products").get_text()


def test_reset_says_what_it_does_to_a_screen_reader(client: TestClient):
    bar = controls(client)
    reset = named(form(bar, "/control/shop/reset"), "button", "Reset")

    hint = bar.find(id=reset["aria-describedby"])

    assert isinstance(hint, Tag) and hint.get_text(strip=True).startswith("Back to the starting set")


def test_a_control_form_for_a_system_not_running_is_not_found(client: TestClient):
    assert client.post("/control/erp/reset").status_code == 404


# -- the tabs ----------------------------------------------------------------------------


def test_a_card_has_a_tab_per_kind_of_entry_then_received_sent_flaky_and_api(client: TestClient):
    shown = tabs(card(page(client)))

    assert [label.split(" ")[0] for label, _href, _current in shown] == SHOP_TABS
    assert [label for label, _href, _current in shown][:4] == ["Products 2", "Orders 0", "Received 0", "Sent 0"]
    assert [href for _label, href, _current in shown] == [
        "/",
        "/?shop=orders",
        "/?shop=received",
        "/?shop=sent",
        "/?shop=flaky",
        "/?shop=api",
    ]


@pytest.mark.parametrize(
    ("system", "title", "kinds"),
    [
        (erp_system, "ERP 1", ["Products", "Prices", "Sales", "Material", "Sales", "Sales", "Material"]),
        (pos_system, "POS 1", ["Invoices", "Items", "Prices"]),
    ],
    ids=["erp-1", "pos-1"],
)
def test_each_system_gets_a_tab_for_every_kind_it_declares(
    clock: Clock, system: Callable[[], SimulatedSystem], title: str, kinds: list[str]
):
    with TestClient(build_app([system()], clock=clock), base_url=BASE_URL) as client:
        shown = tabs(card(page(client), title))

    assert [label.split(" ")[0] for label, _href, _current in shown] == [*kinds, "Received", "Sent", "Flaky", "API"]


def test_the_first_tab_is_shown_unless_the_address_names_another(client: TestClient):
    assert shown_tab(card(page(client))) == "Products 2"
    assert shown_tab(card(page(client, "/?shop=flaky"))) == "Flaky 0"


def test_a_tab_link_keeps_the_tab_every_other_card_shows(two: TestClient):
    soup = page(two, "/?shop=flaky&erp-1=prices")

    assert tab_hrefs(card(soup))["API"] == "/?erp-1=prices&shop=api"
    assert tab_hrefs(card(soup, "ERP 1"))["Products"] == "/?shop=flaky"


@pytest.mark.parametrize(
    "query", ["?shop=nothing", "?elsewhere=flaky", "?shop=https://evil.example", "?shop=&erp-1=//evil.example"]
)
def test_an_address_naming_no_known_system_or_tab_shows_the_first_tabs(two: TestClient, query: str):
    soup = page(two, "/" + query)

    assert (shown_tab(card(soup)), shown_tab(card(soup, "ERP 1"))) == ("Products 2", "Products 5")


def test_the_flaky_tab_count_warns_while_a_scenario_is_in_effect(client: TestClient):
    client.put("/api/systems/shop/scenarios/failed-call", json={"on": True})

    flaky = named(part(card(page(client)), "nav", "tabs"), "a", "Flaky")

    assert (flaky.get_text(" ", strip=True), flaky["class"]) == ("Flaky 1", ["tab", "warn"])


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/control/shop/scenarios", {"on": "failed-call"}),
        ("/control/shop/flaky", {"on": "false"}),
        ("/control/shop/scenarios/every", {"on": "true"}),
        ("/control/shop/reset", {}),
        ("/control/shop/mode", {"mode": "automatic"}),
        ("/control/shop/entries/products", {"code": "P-9", "name": "Grill", "price": "8"}),
        ("/control/shop/delete/products/P-2", {}),
    ],
    ids=["scenarios", "flaky", "every", "reset", "mode", "add", "delete"],
)
def test_a_form_answers_with_the_page_on_the_same_tabs(two: TestClient, path: str, data: dict[str, str]):
    answer = two.post(f"{path}?shop=flaky&erp-1=prices", data=data)

    assert (answer.status_code, answer.headers["location"]) == (303, "/?shop=flaky&erp-1=prices")


@pytest.mark.parametrize(
    "query",
    ["?shop=//evil.example", "?next=https://evil.example", "?shop=flaky%0d%0aLocation:%20https://evil.example"],
    ids=["tab-that-is-an-address", "unknown-parameter", "header-in-a-tab"],
)
def test_a_form_answer_never_leads_off_the_page(client: TestClient, query: str):
    answer = client.post(f"/control/shop/reset{query}")

    assert (answer.status_code, answer.headers["location"]) == (303, "/")


def test_every_form_on_a_tab_posts_with_the_page_tabs(two: TestClient):
    actions = [str(one["action"]) for one in card(page(two, "/?shop=flaky&erp-1=prices")).find_all("form")]

    assert actions and all(action.endswith("?shop=flaky&erp-1=prices") for action in actions)


# -- a kind it serves: its table, Edit, Delete, the add form --------------------------------


def test_the_products_table_shows_each_product_with_edit_and_delete(client: TestClient):
    products = table(card(page(client)), "Products")
    kettle = row_named(products, "Kettle")

    assert headers(products)[:3] == ["Code", "Name", "Price"]
    assert rows(products)[0][:3] == ["P-1", "Kettle", "30.00"]
    assert named(kettle, "a", "Edit")["href"] == "/?edit=shop.products.P-1"
    delete = named(kettle, "button", "Delete").find_parent("form")
    assert delete is not None and delete["action"] == "/control/shop/delete/products/P-1"


def test_edit_and_delete_keep_the_page_tabs(two: TestClient):
    kettle = row_named(table(card(page(two, "/?erp-1=prices")), "Products"), "Kettle")

    assert named(kettle, "a", "Edit")["href"] == "/?erp-1=prices&edit=shop.products.P-1"
    delete = named(kettle, "button", "Delete").find_parent("form")
    assert delete is not None and delete["action"] == "/control/shop/delete/products/P-1?erp-1=prices"


def test_each_edit_link_and_delete_button_keeps_an_id_of_its_own(client: TestClient):
    kettle = row_named(table(card(page(client)), "Products"), "Kettle")

    ids = (named(kettle, "a", "Edit").get("id"), named(kettle, "button", "Delete").get("id"))

    assert ids == ("edit-shop-products-P_2d_1", "delete-shop-products-P_2d_1")


def test_rows_of_different_kinds_and_keys_never_share_an_id():
    assert row_id("shop", "products", "a-b") != row_id("shop", "products-a", "b")
    assert row_id("erp-1", "products", "b") != row_id("erp", "1-products", "b")


@pytest.mark.parametrize("tag", ["a", "button"])
def test_edit_and_delete_name_their_entry_to_a_screen_reader(client: TestClient, tag: str):
    control = row_named(table(card(page(client)), "Products"), "Kettle").find(tag)
    assert isinstance(control, Tag)

    hidden = control.find("span", class_="visually-hidden")

    assert isinstance(hidden, Tag) and hidden.get_text(strip=True) == "P-1"
    assert control.get_text(" ", strip=True) in ("Edit P-1", "Delete P-1")


def test_edit_opens_the_row_as_a_form_in_place(client: TestClient):
    products = table(card(page(client, "/?edit=shop.products.P-1")), "Products")

    price = labelled(products, "Price")
    save = products.find("button", string="Save")
    assert price["value"] == "30.00"
    assert isinstance(save, Tag)
    save_form = save.find_parent("form")
    assert save_form is not None and price["form"] == save_form["id"]
    assert save_form["action"] == "/control/shop/entries/products/P-1"
    assert named(products, "a", "Cancel")["href"] == "/"


def test_a_row_edited_from_another_tab_is_shown_on_its_own_tab(client: TestClient):
    soup = card(page(client, "/?shop=flaky&edit=shop.products.P-1"))

    assert shown_tab(soup) == "Products 2"
    assert named(table(soup, "Products"), "a", "Cancel")["href"] == "/"  # back to the tab the row is on


def test_saving_an_edited_row_answers_with_the_page_again(client: TestClient):
    answer = client.post("/control/shop/entries/products/P-1", data={"name": "Kettle", "price": "27.50"})

    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert rows(table(card(page(client)), "Products"))[0][:3] == ["P-1", "Kettle", "27.50"]


def test_an_edit_refused_keeps_the_row_open_with_the_problem(client: TestClient):
    answer = client.post("/control/shop/entries/products/P-1", data={"name": "Kettle", "price": "cheap"})

    products = table(card(soup_of(answer)), "Products")
    assert answer.status_code == 400
    assert labelled(products, "Price")["value"] == "cheap"
    assert "Price must be a number" in products.get_text()


def test_an_entry_field_asks_for_the_keypad_its_kind_needs(client: TestClient):
    add = form(card(page(client)), "/control/shop/entries/products")

    assert [labelled(add, label).get("inputmode") for label in ("Code", "Price")] == [None, "decimal"]


@pytest.mark.parametrize(
    ("path", "data", "label", "untouched"),
    [
        ("/control/shop/entries/products", {"code": "P-9", "name": "Grill", "price": "cheap"}, "Price", "Name"),
        ("/control/shop/entries/products", {"code": "P-1", "name": "Grill", "price": "8"}, "Code", "Name"),
        ("/control/shop/entries/products/P-1", {"name": "Kettle", "price": "cheap"}, "Price", "Name"),
        ("/control/shop/mix", {"interval_seconds": "0"}, "Every (seconds)", "Adds"),
        ("/control/shop/mix", {"adds": "-1"}, "Adds", "Every (seconds)"),
        ("/control/shop/scenarios", {"on": "failed-call", "share-failed-call": "0"},
         "Share of calls for Failed call, per cent", "Share of calls for Refused call, per cent"),
        ("/control/shop/scenarios/every", {"share": "0"}, "Share for all", "Share of calls for Refused call, per cent"),
    ],
    ids=["add-value", "add-key-taken", "edit", "mix-interval", "mix-count", "scenario-share", "share-for-all"],
)  # fmt: skip
def test_a_refused_form_ties_its_alert_to_the_field_it_is_about(
    client: TestClient, path: str, data: dict[str, str], label: str, untouched: str
):
    client.put("/api/systems/shop/mode", json={"mode": "automatic", "interval_seconds": 3600})

    answer = client.post(path, data=data)

    soup = card(soup_of(answer))
    alert = soup.find(role="alert")
    field, other = labelled(soup, label), labelled(soup, untouched)
    assert answer.status_code == 400
    assert isinstance(alert, Tag) and alert.get("id")
    assert (field.get("aria-invalid"), field.get("aria-describedby")) == ("true", alert["id"])
    assert (other.get("aria-invalid"), other.get("aria-describedby")) == (None, None)


def test_a_form_refused_shows_its_card_on_the_tab_it_is_on(client: TestClient):
    answer = client.post("/control/shop/entries/products?shop=api", data={"code": "P-1", "name": "Grill"})

    assert shown_tab(card(soup_of(answer))) == "Products 2"


def test_deleting_a_product_answers_with_the_page_again(client: TestClient):
    answer = client.post("/control/shop/delete/products/P-1")

    assert (answer.status_code, answer.headers["location"]) == (303, "/")
    assert "Kettle" not in table(card(page(client)), "Products").get_text()


def test_deleting_a_product_already_gone_shows_the_problem_in_the_card(client: TestClient):
    client.post("/control/shop/delete/products/P-1")

    answer = client.post("/control/shop/delete/products/P-1")

    assert answer.status_code == 400
    assert "Products hold no 'P-1'" in card(soup_of(answer)).get_text()


def test_saving_the_row_of_a_key_ending_in_delete_changes_that_entry_alone(client: TestClient):
    client.post("/control/shop/entries/products", data={"code": "K", "name": "Plain", "price": "1"})
    client.post("/control/shop/entries/products", data={"code": "K/delete", "name": "Slashed", "price": "1"})

    answer = client.post("/control/shop/entries/products/K%2Fdelete", data={"name": "Slashed", "price": "2"})

    prices = {row[0]: row[2] for row in rows(table(card(page(client)), "Products"))}
    assert answer.status_code == 303
    assert (prices["K"], prices["K/delete"]) == ("1.00", "2.00")


def test_the_row_of_a_key_holding_a_slash_is_deleted_by_its_button(client: TestClient):
    client.post("/control/shop/entries/products", data={"code": "K/1", "name": "Slashed", "price": "1"})
    delete_form = named(row_named(table(card(page(client)), "Products"), "Slashed"), "button", "Delete").parent
    assert delete_form is not None

    answer = client.post(str(delete_form["action"]))

    assert answer.status_code == 303
    assert "Slashed" not in table(card(page(client)), "Products").get_text()


def test_the_add_form_sits_under_the_products_table(client: TestClient):
    add = form(card(page(client)), "/control/shop/entries/products")

    assert add.find_parent("table") is None
    assert [labelled(add, label)["name"] for label in ("Code", "Name", "Price")] == ["code", "name", "price"]
    assert add.find("button", string="Add") is not None


def test_an_added_product_shows_in_the_products_table(client: TestClient):
    answer = client.post("/control/shop/entries/products", data={"code": "P-9", "name": "Grill", "price": "8"})

    assert answer.status_code == 303
    assert ["P-9", "Grill", "8.00"] in [row[:3] for row in rows(table(card(page(client)), "Products"))]


def test_an_add_refused_keeps_what_was_typed_with_the_problem(client: TestClient):
    answer = client.post("/control/shop/entries/products", data={"code": "P-1", "name": "Grill", "price": "8"})

    add = form(card(soup_of(answer)), "/control/shop/entries/products")
    assert answer.status_code == 400
    assert "already hold 'P-1'" in add.get_text()
    assert labelled(add, "Name")["value"] == "Grill"


# -- a kind it is sent, the calls received --------------------------------------------------


def test_what_the_system_was_sent_shows_on_its_kind_tab_with_no_form(client: TestClient):
    client.put("/systems/shop/orders/P-1", json={"quantity": 12})

    shown = panel(client, "?shop=orders")
    orders = table(shown, "Sent to it: Orders")

    assert (headers(orders), rows(orders)) == (["Code", "Quantity"], [["P-1", "12"]])
    assert shown.find("form") is None


def test_the_received_tab_lists_a_refused_read_with_its_time(client: TestClient):
    client.put("/api/systems/shop/scenarios/refused-call", json={"on": True, "share": 100})
    client.get("/systems/shop/products")

    calls = table(panel(client, "?shop=received"), "Calls received, newest first")

    assert headers(calls) == ["When", "Call", "Answer", "Time"]
    when, call, answer, took = rows(calls)[0]
    assert (when, call, answer) == ("08:00:00", "GET /products", "Refused call")
    assert took.endswith(" ms")
    assert calls.find("td", class_="bad") is not None


@pytest.mark.parametrize(("milliseconds", "shown"), [(0, "0 ms"), (999, "999 ms"), (1000, "1.0 s"), (5034, "5.0 s")])
def test_the_time_a_call_took_reads_in_milliseconds_then_seconds(milliseconds: int, shown: str):
    assert time_taken(milliseconds) == shown


@pytest.mark.parametrize(
    ("tab", "caption"), [("orders", "Sent to it: Orders"), ("received", "Calls received, newest first")]
)
def test_a_table_with_nothing_yet_says_so_across_its_columns(client: TestClient, tab: str, caption: str):
    empty = table(panel(client, f"?shop={tab}"), caption)

    cell = empty.find("td")
    assert isinstance(cell, Tag) and cell.get_text(strip=True) == "Nothing yet."
    assert cell["colspan"] == str(len(headers(empty)))


# -- the Flaky tab --------------------------------------------------------------------------


def test_the_flaky_calls_switch_posts_the_other_state(client: TestClient):
    bar = part(panel(client), "div", "flaky-top")

    switch = bar.find("button", role="switch")
    switch_form = form(bar, "/control/shop/flaky?shop=flaky")

    assert isinstance(switch, Tag) and switch.find_parent("form") is switch_form
    assert switch["aria-checked"] == "true"
    label = bar.find(id=switch["aria-labelledby"])
    assert isinstance(label, Tag) and label.get_text(strip=True) == "Flaky calls"
    assert hidden_value(switch_form, "on") == "false"


def test_flaky_calls_switched_off_on_the_page_answer_a_program(client: TestClient):
    client.put("/api/systems/shop/scenarios/failed-call", json={"on": True})

    answer = client.post("/control/shop/flaky?shop=flaky", data={"on": "false"})

    shown = panel(client)
    switch = shown.find("button", role="switch")
    assert (answer.status_code, client.get("/systems/shop/products").status_code) == (303, 200)
    assert isinstance(switch, Tag) and switch["aria-checked"] == "false"
    assert hidden_value(shown, "on") == "true"
    assert "Flaky calls are off: no scenario applies to Shop, and each keeps its setting." in text(shown)
    assert labelled(shown, "Failed call").has_attr("checked")


def test_the_flaky_calls_switch_refuses_anything_but_on_or_off(client: TestClient):
    answer = client.post("/control/shop/flaky?shop=flaky", data={"on": "maybe"})

    bar = part(card(soup_of(answer)), "div", "flaky-top")
    assert answer.status_code == 400
    assert "On must be true or false, not 'maybe'." in bar.get_text()


@pytest.mark.parametrize(("button", "on"), [("All on", True), ("All off", False)])
def test_all_on_and_all_off_set_every_scenario(client: TestClient, button: str, on: bool):
    every = named(part(panel(client), "div", "flaky-top"), "button", button)
    every_form = every.parent
    assert every_form is not None and every_form["action"] == "/control/shop/scenarios/every?shop=flaky"
    client.put("/api/systems/shop/scenarios/slow-call", json={"on": not on})

    answer = client.post(str(every_form["action"]), data={str(every["name"]): str(every["value"])})

    scenarios = client.get("/api/systems/shop").json()["scenarios"]
    assert answer.status_code == 303
    assert {scenario["on"] for scenario in scenarios} == {on}


def test_share_for_all_gives_every_scenario_one_share(client: TestClient):
    share_form = labelled(panel(client), "Share for all").parent
    assert share_form is not None and share_form.find("button", string="Apply") is not None

    client.post(str(share_form["action"]), data={"share": "25"})

    assert {scenario["share"] for scenario in client.get("/api/systems/shop").json()["scenarios"]} == {25}
    assert labelled(panel(client), "Share for all")["value"] == "25"


def test_share_for_all_starts_at_the_share_most_scenarios_have(client: TestClient):
    client.put("/api/systems/shop/scenarios", json={"share": 30})
    client.put("/api/systems/shop/scenarios/failed-call", json={"share": 50})

    assert labelled(panel(client), "Share for all")["value"] == "30"


def test_share_for_all_starts_at_100_when_two_shares_are_as_common(client: TestClient):
    names = [scenario["name"] for scenario in client.get("/api/systems/shop").json()["scenarios"]]
    for number, name in enumerate(names):
        client.put(f"/api/systems/shop/scenarios/{name}", json={"share": 20 if number % 2 else 40})

    assert len(names) % 2 == 0
    assert labelled(panel(client), "Share for all")["value"] == "100"


def test_the_knobs_are_grouped_every_system_then_this_system_only(two: TestClient):
    shown = panel(two, "?erp-1=flaky", "ERP 1")

    assert [legend.get_text(strip=True) for legend in shown.find_all("legend")] == ["Every system", "This system only"]
    assert "Stale ETag" in shown.find_all("fieldset")[1].get_text()
    assert [legend.get_text(strip=True) for legend in panel(two).find_all("legend")] == ["Every system"]


def test_a_knob_is_a_checkbox_with_its_label_what_it_does_and_its_share(client: TestClient):
    shown = panel(client)
    checkbox = labelled(shown, "Call limit reached")

    what = shown.find(id=checkbox["aria-describedby"])

    assert (checkbox["type"], checkbox["name"], checkbox["value"]) == ("checkbox", "on", "call-limit-reached")
    assert isinstance(what, Tag) and what.get_text(strip=True) == "429, with Retry-After 60 seconds"
    assert labelled(shown, "Share of calls for Call limit reached, per cent")["value"] == "100"


def test_the_knobs_form_switches_a_scenario_on_for_a_share(client: TestClient):
    assert form(panel(client), "/control/shop/scenarios?shop=flaky").find("button", string="Save") is not None

    answer = client.post(
        "/control/shop/scenarios?shop=flaky", data={"on": "call-limit-reached", "share-call-limit-reached": "100"}
    )

    assert (answer.status_code, answer.headers["location"]) == (303, "/?shop=flaky")
    assert client.get("/systems/shop/products").status_code == 429


@pytest.mark.parametrize(
    ("share", "says"),
    [("0", "The share must be from 1 to 100"), ("--1", "The share must be a whole number")],
    ids=["out-of-range", "two-minus-signs"],
)
def test_a_share_refused_shows_the_problem_on_the_flaky_tab(client: TestClient, share: str, says: str):
    answer = client.post("/control/shop/scenarios", data={"on": "failed-call", "share-failed-call": share})

    soup = card(soup_of(answer))
    assert answer.status_code == 400
    assert shown_tab(soup) == "Flaky 0"
    assert says in form(soup, "/control/shop/scenarios?shop=flaky").get_text()


def test_a_scenarios_form_refused_switches_no_scenario(client: TestClient):
    client.post(
        "/control/shop/scenarios",
        data={"on": ["refused-call", "failed-call"], "share-refused-call": "50", "share-failed-call": "0"},
    )

    scenarios = client.get("/api/systems/shop").json()["scenarios"]
    assert [scenario["name"] for scenario in scenarios if scenario["on"]] == []


def test_a_share_for_all_refused_shows_the_problem_in_the_bar(client: TestClient):
    answer = client.post("/control/shop/scenarios/every", data={"share": "lots"})

    bar = part(card(soup_of(answer)), "div", "flaky-top")
    assert answer.status_code == 400
    assert "The share must be a whole number, not 'lots'." in bar.get_text()
    assert labelled(bar, "Share for all")["value"] == "lots"


# -- the API tab ----------------------------------------------------------------------------


def test_the_api_tab_lists_each_call_and_webhook_with_its_method_and_what_it_does(two: TestClient):
    calls = table(panel(two, "?shop=api"), "Calls a program can make")

    assert headers(calls) == ["Method", "Path", "What it does"]
    assert rows(calls) == [
        ["GET", "/products", "Every product"],
        ["PUT", "/orders/{code}", "Take an order"],
        ["POST", "to the hub address", "Says an order was taken"],
    ]
    assert calls.find_all("span", class_="method")[0]["class"] == ["method", "GET"]


def test_the_api_tab_links_to_the_description_to_download(two: TestClient):
    link = named(panel(two, "?shop=api"), "a", "Download")

    assert (link["href"], link["download"]) == ("/api/systems/shop/openapi.json", "shop-openapi.json")
    assert two.get(str(link["href"])).json() == DESCRIPTION


def test_a_system_without_a_description_says_it_describes_no_calls(client: TestClient):
    shown = panel(client, "?shop=api")

    assert (text(shown), shown.find("table")) == ("Shop describes no calls.", None)


def test_the_api_tab_shortens_a_long_path_keeping_its_ends(two: TestClient):
    calls = table(panel(two, "?erp-1=api", "ERP 1"), "Calls a program can make")

    paths = [row[1] for row in rows(calls)]

    assert "/oauth/token" in paths
    assert "/http/fcon/read/…/API_PRODUCT_SRV/A_Product" in paths


# -- the parts that refresh themselves ---------------------------------------------------------


@pytest.mark.parametrize("tab", ["products", "orders", "received", "sent"])
def test_a_data_tab_refreshes_itself_every_two_seconds(client: TestClient, tab: str):
    live = card(page(client, f"/?shop={tab}")).select_one(f'[hx-get^="/fragments/shop/{tab}"]')

    assert isinstance(live, Tag)
    assert (live["hx-trigger"], live["hx-swap"]) == ("every 2s", "innerHTML")


def test_a_refreshed_part_keeps_the_page_tabs(two: TestClient):
    live = card(page(two, "/?shop=orders&erp-1=prices")).select_one("[hx-get]")

    assert isinstance(live, Tag) and live["hx-get"] == "/fragments/shop/orders?shop=orders&erp-1=prices"


@pytest.mark.parametrize("tab", ["flaky", "api"])
def test_the_flaky_and_api_tabs_do_not_refresh_themselves(client: TestClient, tab: str):
    assert card(page(client, f"/?shop={tab}")).select_one("[hx-get]") is None


def test_the_entries_do_not_refresh_while_a_row_is_edited(client: TestClient):
    assert card(page(client, "/?edit=shop.products.P-1")).select_one("[hx-get]") is None


def test_the_products_part_holds_the_products_as_they_are_now(client: TestClient):
    client.put("/api/systems/shop/entries/products/P-1", json={"price": "27.50"})

    answer = client.get("/fragments/shop/products", headers={"HX-Request": "true"})

    assert rows(table(soup_of(answer), "Products"))[0][:3] == ["P-1", "Kettle", "27.50"]


def test_the_received_part_holds_the_calls_as_they_are_now(client: TestClient):
    client.put("/systems/shop/orders/P-1", json={"quantity": 12})

    soup = soup_of(client.get("/fragments/shop/received"))

    assert rows(table(soup, "Calls received, newest first"))[0][1] == "PUT /orders/P-1"


@pytest.mark.parametrize(("tab", "says"), [("flaky", "does not refresh itself"), ("stock", "has no tab 'stock'")])
def test_a_part_that_does_not_refresh_itself_is_not_found(client: TestClient, tab: str, says: str):
    answer = client.get(f"/fragments/shop/{tab}")

    assert answer.status_code == 404 and says in answer.json()["detail"]


def test_an_edit_address_that_names_nothing_opens_no_row(client: TestClient):
    assert table(card(page(client, "/?edit=nothing")), "Products").find("button", string="Save") is None


# -- the words a person reads ------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?erp-1=prices&pos-1=items",
        "?erp-1=received&pos-1=prices",
        "?erp-1=sent&pos-1=sent",
        "?erp-1=flaky&pos-1=flaky",
        "?erp-1=api&pos-1=api",
    ],
)
def test_the_page_never_names_the_vendor_systems_it_imitates(clock: Clock, query: str):
    with TestClient(build_app([erp_system(), pos_system()], clock=clock), base_url=BASE_URL) as client:
        client.post("/systems/erp-1/oauth/token", data={"grant_type": "client_credentials"}, auth=("a", "b"))
        client.get("/systems/erp-1/http/fcon/read/sap/opu/odata/sap/API_PRODUCT_SRV/A_Product")
        shown = page(client, "/" + query).get_text()

    assert re.search(r"\b(sap|zakya|zoho|cpi|s/4)\b", shown, re.IGNORECASE) is None


# -- what the API tab reads of a description ---------------------------------------------------


def test_a_description_that_is_not_an_openapi_document_is_a_mistake(tmp_path: Path):
    document = tmp_path / "openapi.json"
    document.write_text('{"openapi": "3.1.0"}', encoding="utf-8")

    with pytest.raises(ValueError, match=r"openapi.json is not an OpenAPI document: it has no paths."):
        api_calls(document)


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        ("/oauth/token", "/oauth/token"),
        ("/a/b/c/d/e/f", "/a/b/c/d/e/f"),
        ("/http/fcon/read/a/b/c/SERVICE/Set", "/http/fcon/read/…/SERVICE/Set"),
        ("/http/fcon/read/a/b/c/SERVICE/Set?$top=1", "/http/fcon/read/…/SERVICE/Set?$top=1"),
    ],
)
def test_a_long_path_is_shortened_keeping_its_first_three_and_last_two_segments(path: str, shown: str):
    assert short_path(path) == shown
