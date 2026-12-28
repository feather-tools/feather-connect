"""A route's What waits page through the whole app, signed in (dashboard-pages, #188; approval-ticks, #198).

The mode, the group, the mass-delete limits and the rules in force, each with its source; the boxes of
what needs approval, ticked and saved; a rule made with the rule maker, or a limit typed, tried before
it is saved, which writes nothing; set, switched off and reset, with the refusals.
"""

import re
from collections.abc import Iterator
from urllib.parse import urlencode

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from data_kit import define_also
from fastapi.testclient import TestClient
from gate_kit import DAY, PRICE_MOVES, prices
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, form_of, page, press, row, signed_in, soup, text_of, words
from server_kit import Ledger, a_catalog

from fcon_server.catalog.known_settings import Kind, UnknownSettingError
from fcon_server.catalog.operator_settings import clear_setting, set_setting
from fcon_server.delivery import listing, trying
from fcon_server.users.rights import Role
from fcon_server.waits_views import refused_text

pytestmark = pytest.mark.database

REQUIRED = {"rules": ["price-moves"], "mass_delete": True}


class Shop:
    """The site with one route "shop" whose flow asks for a person when a price change > 30%."""

    def __init__(self, site: Site, settings: dict[str, str] | None = None, **items: object) -> None:
        self.site = site
        definition = {"settings": PRICE_MOVES if settings is None else settings, **items}
        dataset_id, routes = a_catalog(site.store, site.context, {"shop": definition})
        self.ledger = Ledger(site.store, site.context, dataset_id, routes["shop"])
        self.name = self.ledger.run(lambda tx: listing.route_name(tx, routes["shop"]))
        self.path = f"/routes/{self.name}/what-waits"

    def set(self, setting: str, value: str | None) -> None:
        """Another operator's change; None clears."""
        caller, store = self.site.as_role(Role.OPERATOR), self.site.store
        if value is None:
            clear_setting(store, caller, self.name, setting, protected=False, kind=Kind.ROUTE)
        else:
            set_setting(store, caller, self.name, setting, value, protected=False, kind=Kind.ROUTE)

    def sent(self, *records: dict[str, object], whole: bool = False) -> None:
        """The orders sent with nothing held."""
        self.ledger.apply(self.ledger.seal(*records, slices=DAY if whole else None))


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def shop(site: Site) -> Shop:
    return Shop(site)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


def two_moves(shop: Shop) -> None:
    """Order 1001 at 100.00 then 200.00, 1002 at 50.00 then 55.00."""
    shop.sent(*prices(o1001="100.00", o1002="50.00"))
    shop.sent(*prices(o1001="200.00", o1002="55.00"))


def tried(shown: BeautifulSoup) -> list[str]:
    return words(shown, ".tried")


def try_value(client: TestClient, shop: Shop, **fields: str) -> BeautifulSoup:
    """The page with a value tried."""
    return page(client, f"{shop.path}?{urlencode(fields)}")


def make_rule(
    client: TestClient, shop: Shop, column: str, condition: str, value: str = "", **more: str
) -> BeautifulSoup:
    """The page with the rule the maker's choices make tried, holding the change alone unless `waits` says more."""
    return try_value(client, shop, column=column, condition=condition, value=value, **{"waits": "change", **more})


def link_of(shown: BeautifulSoup, text: str) -> str:
    """The address of the link whose text, the words for a screen reader included, is `text`."""
    return next(str(each["href"]) for each in shown.select("main a") if text_of(each) == text)


def maker_of(shown: BeautifulSoup) -> dict[str, str]:
    """The rule maker's fields as the page has them: each text field's value, each list's option chosen."""
    form = shown.select_one("form.add-rule")
    assert form is not None
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    for each in form.select("select"):
        chosen = each.select_one("option[selected]")
        fields[str(each["name"])] = "" if chosen is None else str(chosen["value"])
    return fields


def boxes_of(shown: BeautifulSoup) -> dict[str, tuple[bool, bool, str]]:
    """Each box of what needs approval by its label: whether it is ticked, whether it is locked, and what waits."""
    found: dict[str, tuple[bool, bool, str]] = {}
    for line in shown.select("form.needs-approval tbody tr"):
        box, label, scope = (
            line.select_one("input[type=checkbox]"),
            line.select_one("th label"),
            line.select_one("select"),
        )
        assert isinstance(box, Tag) and isinstance(label, Tag) and isinstance(scope, Tag)
        chosen = scope.select_one("option[selected]")
        found[text_of(label)] = (
            box.has_attr("checked"),
            box.has_attr("disabled"),
            "" if chosen is None else text_of(chosen),
        )
    return found


def save_choices(client: TestClient, shown: BeautifulSoup, ticked: dict[str, str], **typed: str) -> Response:
    """Sends the boxes' form as a browser does, the boxes of these keys ticked, each with the scope given."""
    form = form_of(shown, "Save choices")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input[type=hidden]")}
    for key, scope in ticked.items():
        sent |= {f"tick.{key}": "on", f"scope.{key}": scope}
    return client.post(str(form["action"]), data=sent | typed)


# -- what is shown -----------------------------------------------------------------------------


def test_the_page_shows_what_waits_where_each_value_is_from_and_what_it_would_have_held(shop: Shop, client: TestClient):
    shop.set("approval-rule.dear", "amount > 150")
    two_moves(shop)

    shown = page(client, shop.path)

    assert words(shown, ".tabs [aria-current=page]") == ["What waits"]
    assert row(shown, "Mode")[1:3] == ["exceptions what a rule or the mass-delete limits hold", "default"]
    assert row(shown, "Group")[1:3] == ["slice a delivery is of one slice", "default"]
    assert row(shown, "price-moves")[1:4] == ["amount change > 30%", "code", "1"]
    dear = row(shown, "dear")
    assert (dear[1], dear[3]) == ("amount > 150", "1")
    assert dear[2].startswith("operator: olive, ")
    assert row(shown, "Number limit")[1:3] == ["100 the most records a delivery deletes without waiting", "default"]
    assert row(shown, "Share limit")[1].startswith("10% ")
    said = words(shown, "main > p")
    assert (
        "how many of the 4 changes this route sent would have been held, each set beside the one sent before it."
        in " ".join(said)
    )
    assert "These limits would have held none of the changes of the last 7 days." in words(shown, "section p")


def test_the_page_says_when_it_counted_only_the_newest(shop: Shop, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    two_moves(shop)
    monkeypatch.setattr(trying, "MOST_CHANGES", 3)

    said = " ".join(words(page(client, shop.path), "main > p"))

    assert "how many of the newest 2 of the 4 changes this route sent" in said


def test_a_route_with_no_rule_and_nothing_sent_says_so(site: Site, client: TestClient):
    shown = page(client, Shop(site, {}).path)

    assert "No rule yet." in " ".join(words(shown, "section p"))
    assert "This route sent nothing in the last 7 days" in " ".join(words(shown, "main > p"))


def test_a_route_that_replaces_slices_says_its_whole_delivery_waits(site: Site, client: TestClient):
    shown = page(client, Shop(site, {}, write_mode="replace_slice").path)

    assert "This route replaces whole slices, so whatever waits makes its whole delivery wait." in words(shown, ".note")


def test_what_the_flow_requires_is_marked_and_not_switched_off(site: Site, client: TestClient):
    shop = Shop(site, approval_required=REQUIRED)
    shown = page(client, shop.path)

    assert row(shown, "price-moves required by the flow")[1] == "amount change > 30%"
    assert row(shown, "Number limit required by the flow")[1].startswith("100 ")
    assert [each for each in words(shown, "main button") if each.startswith("Switch off")] == []


def test_an_operators_value_that_no_longer_applies_is_told_and_can_be_dropped(site: Site, client: TestClient):
    shop = Shop(site, {"approval-rule.is-odd": "flow code", **PRICE_MOVES})
    shop.set("approval-rule.is-odd", "flow code, hold delivery")
    shop.set("approval-rule.price-moves", "amount change > 50%")
    with shop.site.store.transaction(shop.site.context) as tx:
        tx.execute(
            """UPDATE fcon.catalog_definition SET definition = definition
                || '{"settings": {"approval-rule.price-moves": "amount change > 30%%"},
                     "approval_required": {"rules": ["price-moves"], "mass_delete": false}}'::jsonb
            WHERE tenant_id = %(tenant_id)s AND name = %(name)s""",
            {"name": shop.name},
        )

    shown = page(client, shop.path)

    assert (
        "The operator's amount change > 50% asks for less than the flow now requires"
        in row(shown, "price-moves required by the flow")[1]
    )
    assert "The operator's flow code, hold delivery is about a check the flow no longer has" in row(shown, "is-odd")[1]
    dropped = press(client, shown, "Drop the operator's value for is-odd")
    after = page(client, dropped.headers["location"])
    assert words(after, "tbody th").count("is-odd") == 0


# -- a value tried, then saved -----------------------------------------------------------------


def test_a_rule_is_added_after_it_was_tried(site: Site, client: TestClient):
    shop = Shop(site, {})
    two_moves(shop)

    shown = make_rule(client, shop, "amount", "change-percent", "30")

    assert tried(shown) == ["'amount change > 30%' would have held 1 change of the last 7 days. Nothing is saved yet."]
    assert site.audited("fcon.operator_setting") == []
    saved = press(client, shown, "Save amount-change")
    assert (saved.status_code, saved.headers["location"]) == (303, f"{shop.path}?changed=approval-rule.amount-change")
    after = page(client, saved.headers["location"])
    assert words(after, ".notice") == ["Saved the change to the rule amount-change."]
    assert (row(after, "amount-change")[1], row(after, "amount-change")[3]) == ("amount change > 30%", "1")


def test_a_rule_once_removed_is_added_again(site: Site, client: TestClient):
    shop = Shop(site, {})
    shop.set("approval-rule.amount-changes", "amount changes")
    removed = press(client, page(client, shop.path), "Remove the rule amount-changes")
    assert "No rule yet." in " ".join(words(page(client, removed.headers["location"]), "section p"))

    saved = press(client, make_rule(client, shop, "amount", "changes", waits="group"), "Save amount-changes")

    assert saved.status_code == 303
    assert row(page(client, shop.path), "amount-changes")[1] == "amount changes, hold group"


def test_a_rule_is_changed_switched_off_and_given_back(shop: Shop, client: TestClient):
    opened = page(client, link_of(page(client, shop.path), "Change price-moves"))
    assert maker_of(opened) == {
        "rule": "price-moves",
        "column": "amount",
        "condition": "change-percent",
        "value": "30",
        "waits": "change",
    }
    assert (words(opened, "section h3"), tried(opened)) == (["Change price-moves"], [])

    shown = make_rule(client, shop, "amount", "change-percent", "20", rule="price-moves")
    saved = press(client, shown, "Save price-moves")
    changed = page(client, saved.headers["location"])
    assert row(changed, "price-moves")[1] == "amount change > 20% The code's own: amount change > 30%"

    off = page(client, press(client, changed, "Switch off price-moves").headers["location"])
    assert row(off, "price-moves")[1].startswith("off")
    assert row(off, "price-moves")[3] == ""

    back = page(client, press(client, off, "Use the code's value for price-moves").headers["location"])
    assert row(back, "price-moves")[1:3] == ["amount change > 30%", "code"]


def test_the_mode_and_what_waits_together_are_changed(shop: Shop, client: TestClient):
    opened = page(client, f"{shop.path}?edit=approval")
    assert [str(each["value"]) for each in opened.select("select[name=value] option[selected]")] == ["exceptions"]
    form = form_of(opened, "Save")
    sent = {str(each["name"]): str(each["value"]) for each in form.select("input")} | {"value": "watch"}

    saved = client.post(str(form["action"]), data=sent)
    together = press(client, page(client, f"{shop.path}?edit=approval-group"), "Save", value="department")

    shown = page(client, together.headers["location"])
    assert saved.status_code == 303
    assert row(shown, "Mode")[1].startswith("watch only what the flow requires; the rest is counted")
    assert row(shown, "Group")[1] == (
        "department changes with the same department are decided together The default: slice"
    )


def test_a_limit_is_tried_and_saved(shop: Shop, client: TestClient):
    shop.sent(*prices(**{f"o{number}": "1.00" for number in range(1, 21)}))
    shop.sent(*prices(o1="1.00"), whole=True)

    shown = try_value(client, shop, edit="mass-delete-share", value="none")
    assert tried(shown) == [
        "With none, these limits would have held none of the changes of the last 7 days. Nothing is saved yet."
    ]
    saved = press(client, shown, "Save mass-delete-share")

    after = page(client, saved.headers["location"])
    assert row(after, "Share limit")[1].startswith("none ") and row(after, "Share limit")[1].endswith(
        "The default: 10%"
    )
    assert words(after, ".notice") == ["Saved the change to the share limit."]


def test_changes_nothing_is_left_to_compare_with_are_told(shop: Shop, client: TestClient):
    two_moves(shop)
    first = shop.ledger.deliveries()[0]
    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    shop.ledger.run(lambda tx: tx.execute(forget, {"id": first}))

    shown = make_rule(client, shop, "amount", "changes")

    assert "2 changes could not be compared: what was there before is no longer known." in tried(shown)[0]
    assert row(shown, "price-moves")[3] == "0 2 not compared"


def test_the_flows_own_check_says_that_its_count_is_not_known_when_it_was_not_asked(site: Site, client: TestClient):
    shop = Shop(site, {"approval-rule.is-odd": "flow code", "approval": "never"})

    shown = page(client, shop.path)

    assert row(shown, "is-odd the flow's own code")[3] == "not known"


@pytest.mark.parametrize("mode", ["never", "watch"])
def test_in_a_mode_that_holds_little_the_page_says_what_would_match(site: Site, client: TestClient, mode: str):
    shop = Shop(
        site, {**PRICE_MOVES, "approval": mode}, approval_required={"rules": ["price-moves"], "mass_delete": False}
    )
    two_moves(shop)

    shown = make_rule(client, shop, "amount", "above", "150")
    required = make_rule(client, shop, "amount", "change-percent", "10", rule="price-moves")

    assert words(shown, ".note") == [
        (
            f"In the mode {mode} only a rule or a limit the flow requires makes anything wait:"
            " the counts of the others are what they would match."
        )
    ]
    assert tried(shown)[0].startswith("'amount > 150' would have matched 1 change")
    assert tried(required)[0].startswith("'amount change > 10%' would have held 1 change")
    assert "These limits would have matched none of the changes of the last 7 days." in words(shown, "section p")
    assert "this route sent would have been matched," in " ".join(words(shown, "main > p"))


def test_a_route_without_a_rule_in_such_a_mode_says_a_new_one_holds_nothing(site: Site, client: TestClient):
    shown = page(client, Shop(site, {"approval": "never"}).path)

    assert "No rule yet. One added below holds nothing in the mode never." in words(shown, "section p")


def test_a_rule_about_a_field_nothing_sends_says_so(shop: Shop, client: TestClient):
    two_moves(shop)

    shown = make_rule(client, shop, "AMOUNT", "change-amount", "5.00")
    press(client, shown, "Save amount-change")

    assert "none of the changes of the last 7 days. No change read sends its field: check its name." in tried(shown)[0]
    assert row(page(client, shop.path), "amount-change")[1] == "AMOUNT change > 5.00 No change read sends its field"
    assert row(shown, "price-moves")[1] == "amount change > 30%"


def test_a_limit_on_personal_data_gives_no_count_to_one_who_may_not_see_it(shop: Shop, client: TestClient):
    define_also(shop.ledger, personal=["customer"])
    shop.set("approval-rule.new", "any new")
    two_moves(shop)

    shown = make_rule(client, shop, "amount", "above", "150")

    assert row(shown, "price-moves")[3] == "not shown"
    assert row(shown, "Every new record")[3] == "2"
    assert tried(shown)[0].startswith(
        "How many changes it would have held is not shown: the dataset has personal fields"
    )
    assert "one limit after another would tell their values" in " ".join(words(shown, "main > p"))
    assert press(client, shown, "Save amount-above").status_code == 303


def test_a_reader_of_personal_data_has_every_count(shop: Shop):
    define_also(shop.ledger, personal=["customer"])
    two_moves(shop)
    with psycopg.connect(shop.site.url) as connection:
        connection.execute("UPDATE fcon.user SET is_personal_data_reader = true WHERE name = 'olive'")

    with signed_in(shop.site) as client:
        shown = make_rule(client, shop, "amount", "above", "150")

    assert (row(shown, "price-moves")[3], tried(shown)[0][:42]) == (
        "1",
        "'amount > 150' would have held 1 change of",
    )


# -- what is refused ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        (
            "rule=price-moves&column=amount&condition=change-percent&value=50&waits=change",
            "the flow requires at least 'amount change > 30%'",
        ),
        (
            "rule=Price!&column=amount&condition=below&value=1",
            "A rule's name is a letter, then up to 63 of a-z, 0-9 and -",
        ),
        ("column=amount&condition=between&value=1", "'between' is not one of the conditions: is less than (<),"),
        ("column=amount&condition=below&value=1&waits=all", "'all' is not one of what waits: the change,"),
        ("column=" + "a" * 300 + "&condition=changes", "A rule of 308 characters is too long"),
        ("edit=mass-delete-number&value=x", "The number limit cannot be 'x': it is a whole number from 0 up, or none."),
        ("edit=mass-delete-number&value=500", "The number limit cannot be '500': the flow requires at least"),
    ],
)
def test_a_value_that_cannot_be_saved_is_refused_when_tried(site: Site, client: TestClient, asked: str, said: str):
    shop = Shop(site, approval_required=REQUIRED)

    answered = client.get(f"{shop.path}?{asked}")

    status, alert = alert_of(answered)
    assert status == 400
    assert said in alert
    assert site.audited("fcon.operator_setting") == []


def test_a_refusal_that_is_not_of_the_value_keeps_its_words():
    assert refused_text(UnknownSettingError(Kind.ROUTE, "colour")) == "a route has no setting named colour"


def test_a_refused_save_keeps_what_was_typed(shop: Shop, client: TestClient):
    opened = page(client, f"{shop.path}?edit=approval-group")

    status, alert = alert_of(answered := press(client, opened, "Save", value=""))

    assert (status, "slice, or the name of a field" in alert) == (400, True)
    assert 'name="value"' in answered.text


def test_a_change_made_since_the_page_was_read_is_not_overwritten(shop: Shop, client: TestClient):
    shown = make_rule(client, shop, "amount", "changes")
    shop.set("approval-rule.amount-changes", "amount > 9")

    status, alert = alert_of(press(client, shown, "Save amount-changes"))

    assert (status, "changed the rule amount-changes since it was read" in alert) == (409, True)
    assert row(page(client, shop.path), "amount-changes")[1] == "amount > 9"


def test_a_protected_environment_asks_why(shop: Shop):
    with signed_in(shop.site, protected=True) as client:
        shown = make_rule(client, shop, "amount", "changes")
        refused = press(client, shown, "Save amount-changes")
        assert alert_of(refused)[0] == 400
        assert "amount changes&#39; would have held" in refused.text  # tried again, to give the reason
        assert maker_of(soup(refused.text))["condition"] == "changes"
        saved = press(client, shown, "Save amount-changes", reason="prices jumped")

    assert saved.status_code == 303
    assert shop.site.audited("fcon.operator_setting")[-1][1:] == ("insert", "prices jumped")


def test_names_and_values_are_escaped(shop: Shop, client: TestClient):
    shop.set("approval-group", "<b>dept</b>")

    answered = client.get(f"{shop.path}?column=<script>alert(1)</script>&condition=changes")

    assert "<b>dept</b>" not in answered.text and "<script>alert" not in answered.text


@pytest.mark.parametrize("setting", ["tries", "on", "approval-rule.Bad%20Name", "nonsense"])
def test_a_setting_not_of_approval_is_not_found_here(shop: Shop, client: TestClient, setting: str):
    form = form_of(page(client, f"{shop.path}?edit=approval-group"), "Save")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    assert client.post(f"{shop.path}/{setting}", data=sent).status_code == 404
    assert client.get(f"{shop.path}?edit={setting}").status_code == 200  # nothing to open


def test_a_viewer_is_refused_the_page_and_its_forms(shop: Shop):
    with signed_in(shop.site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None
        fields = {"csrf_token": str(token["value"]), "version": "0", "change": "set", "value": "any new"}
        seen, pressed = viewer.get(shop.path), viewer.post(f"{shop.path}/approval-rule.price", data=fields)

    assert (seen.status_code, pressed.status_code) == (403, 403)
    assert shop.site.audited("fcon.tenant")[-1][1] == "refused"
    assert shop.site.audited("fcon.operator_setting") == []


def test_a_route_that_is_not_there_is_not_found(shop: Shop, client: TestClient):
    form = form_of(page(client, f"{shop.path}?edit=approval-group"), "Save")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    assert client.get("/routes/no.route/what-waits").status_code == 404
    assert client.post("/routes/no.route/what-waits/approval-group", data=sent).status_code == 404


# -- the boxes of what needs approval --------------------------------------------------------------


def test_the_boxes_show_what_holds_now_with_its_source_and_count(shop: Shop, client: TestClient):
    shop.set("approval-rule.gone", "any delete, hold group")
    two_moves(shop)

    shown = page(client, shop.path)

    assert boxes_of(shown) == {
        "Every delete": (True, False, "its group"),
        "Every new record": (False, False, "the change"),
        "Every update": (False, False, "the change"),
    }
    assert row(shown, "Every delete")[2].startswith("operator: olive, ")
    assert (row(shown, "Every new record")[2:], row(shown, "Every update")[2:]) == (["default", "2"], ["default", "2"])
    assert words(shown, "#rules ~ table tbody th") == ["price-moves"]  # the boxes' rules are not in the rules table


def test_each_flow_code_rule_has_a_box_of_its_own(site: Site, client: TestClient):
    shown = page(client, Shop(site, {"approval-rule.is-odd": "flow code"}).path)

    assert boxes_of(shown)["is-odd"] == (True, False, "the change")
    assert row(shown, "is-odd the flow's own code")[2:] == ["code", "0"]


def test_a_box_the_flow_requires_is_locked_and_says_why(site: Site, client: TestClient):
    required = {"rules": ["deletes"], "mass_delete": False}
    shown = page(client, Shop(site, {"approval-rule.deletes": "any delete"}, approval_required=required).path)

    box = shown.select_one("#box-any-delete")
    assert box is not None and box["aria-describedby"] == "required-any-delete"
    assert boxes_of(shown)["Every delete"] == (True, True, "the change")
    assert words(shown, "#required-any-delete") == ["The flow requires it, so it can't be unticked."]
    assert (
        "required by the flow"
        in row(shown, "Every delete required by the flow The flow requires it, so it can't be unticked.")[0]
    )
    assert shown.select("select#scope-any-delete[disabled]") != []


def test_in_no_approval_only_what_the_flow_requires_stays_ticked(site: Site, client: TestClient):
    required = {"rules": ["deletes"], "mass_delete": False}
    settings = {"approval": "never", "approval-rule.deletes": "any delete", "approval-rule.new": "any new"}
    shown = page(client, Shop(site, settings, approval_required=required).path)

    assert boxes_of(shown) == {
        "Every delete": (True, True, "the change"),
        "Every new record": (False, True, "the change"),
        "Every update": (False, True, "the change"),
    }
    assert 'In "No approval" only what the flow requires waits.' in " ".join(words(shown, "#needs-approval ~ .notice"))
    assert [each for each in words(shown, "main button") if each == "Save choices"] == []


def test_a_box_ticked_is_saved_and_holds(shop: Shop, client: TestClient):
    saved = save_choices(client, page(client, shop.path), {"any-delete": "delivery"})

    assert (saved.status_code, saved.headers["location"]) == (303, f"{shop.path}?changed=needs-approval")
    after = page(client, saved.headers["location"])
    assert words(after, "main > .notice") == ["Saved the change to what needs approval."]
    assert boxes_of(after)["Every delete"] == (True, False, "the whole delivery")
    assert shop.site.audited("fcon.operator_setting")[-1][:2] == (shop.site.context.actor, "insert")


def test_a_box_unticked_goes_back_to_the_flows_own(shop: Shop, client: TestClient):
    shop.set("approval-rule.any-update", "any update")

    saved = save_choices(client, page(client, shop.path), {})

    after = page(client, saved.headers["location"])
    assert boxes_of(after)["Every update"] == (False, False, "the change")
    assert row(after, "Every update")[2] == "default"


def test_saving_the_boxes_in_no_approval_changes_nothing(site: Site, client: TestClient):
    shop = Shop(site, {"approval": "never", "approval-rule.new": "any new"})
    form = page(client, shop.path).select_one("form.needs-approval")
    assert form is not None

    sent = {str(each["name"]): str(each["value"]) for each in form.select("input[type=hidden]")} | {
        "tick.any-delete": "on"
    }

    assert client.post(shop.path, data=sent).status_code == 303
    assert site.audited("fcon.operator_setting") == []


def test_boxes_changed_since_the_page_was_read_are_not_overwritten(shop: Shop, client: TestClient):
    shown = page(client, shop.path)
    shop.set("approval-rule.any-delete", "any delete, hold delivery")

    status, alert = alert_of(save_choices(client, shown, {"any-delete": "change"}))

    assert (status, "Someone else changed the choices of what needs approval since it was read" in alert) == (409, True)
    assert boxes_of(page(client, shop.path))["Every delete"] == (True, False, "the whole delivery")


def test_a_box_refused_says_why_and_saves_nothing_after_it(shop: Shop):
    with signed_in(shop.site, protected=True) as client:
        shown = page(client, shop.path)
        refused = save_choices(client, shown, {"any-delete": "change", "any-new": "change"})
        saved = save_choices(client, shown, {"any-delete": "change"}, reason="deletes need a look")

    assert alert_of(refused)[0] == 400
    assert (saved.status_code, shop.site.audited("fcon.operator_setting")[-1][1:]) == (
        303,
        ("insert", "deletes need a look"),
    )


@pytest.mark.parametrize(
    "sent", [{"tick.any-delete": "on", "scope.any-delete": "all"}, {"version.approval-rule.x": "x"}]
)
def test_a_scope_or_version_that_is_not_one_is_refused(shop: Shop, client: TestClient, sent: dict[str, str]):
    form = form_of(page(client, shop.path), "Save choices")
    token = {str(each["name"]): str(each["value"]) for each in form.select("input[name=csrf_token]")}

    assert client.post(shop.path, data=token | sent).status_code == 400


# -- the rule maker ------------------------------------------------------------------------------


def test_the_rule_maker_offers_the_columns_sent(shop: Shop, client: TestClient):
    two_moves(shop)

    shown = page(client, shop.path)

    assert words(shown, "#rule-column option") == ["amount", "order_id", "ordered_at"]
    assert words(shown, "#rule-condition option") == [
        "is less than (<)",
        "is more than (>)",
        "changes by more than a percentage",
        "changes by more than an amount",
        "changes at all",
    ]
    assert words(shown, "#rule-waits option") == ["the change", "its group", "the whole delivery"]


def test_with_nothing_sent_the_column_is_typed(shop: Shop, client: TestClient):
    shown = page(client, shop.path)

    assert shown.select("input#rule-column") != []
    assert words(shown, "#rule-column-detail") == [
        "No change of the last 7 days sent a field to choose from: type the column's name."
    ]


def test_to_one_who_may_not_see_personal_fields_the_column_is_typed(shop: Shop, client: TestClient):
    define_also(shop.ledger, personal=["customer"])
    two_moves(shop)

    assert words(page(client, shop.path), "#rule-column-detail")[0].startswith("The dataset has personal fields")


def test_a_rule_made_is_named_after_its_column_and_condition_not_one_taken(shop: Shop, client: TestClient):
    shop.set("approval-rule.amount-below", "amount < 1")

    shown = make_rule(client, shop, "amount", "below", "2.50")

    assert maker_of(shown) == {"column": "amount", "condition": "below", "value": "2.50", "waits": "change"}
    assert press(client, shown, "Save amount-below-2").status_code == 303
    assert row(page(client, shop.path), "amount-below-2")[1] == "amount < 2.50"


def test_a_rule_saved_in_words_is_shown_with_symbols(site: Site, client: TestClient):
    shown = page(client, Shop(site, {"approval-rule.dear": "amount above 150"}).path)

    assert row(shown, "dear")[1] == "amount > 150"


def test_a_rule_switched_off_whose_flows_is_about_a_column_stays_in_the_rules(shop: Shop, client: TestClient):
    shop.set("approval-rule.price-moves", "off")

    shown = page(client, shop.path)

    assert row(shown, "price-moves")[1].startswith("off")
    assert maker_of(page(client, link_of(shown, "Change price-moves")))["value"] == "30"


def test_a_field_holding_a_nul_is_refused(shop: Shop, client: TestClient):
    form = form_of(page(client, shop.path), "Save choices")
    token = {str(each["name"]): str(each["value"]) for each in form.select("input[name=csrf_token]")}

    assert client.post(shop.path, data=token | {"reason": "a\0b"}).status_code == 400


def test_a_box_ticked_where_its_name_holds_another_rule_takes_the_next(site: Site, client: TestClient):
    required = {"rules": ["any-delete"], "mass_delete": False}
    shop = Shop(site, {"approval-rule.any-delete": "amount > 1"}, approval_required=required)

    saved = save_choices(client, page(client, shop.path), {"any-delete": "change"})

    assert saved.status_code == 303
    after = page(client, shop.path)
    assert (boxes_of(after)["Every delete"][0], row(after, "any-delete required by the flow")[1]) == (
        True,
        "amount > 1",
    )


def test_a_rule_sent_back_that_is_no_rule_leaves_the_maker_empty(shop: Shop, client: TestClient):
    token = page(client, shop.path).select_one("input[name=csrf_token]")
    assert token is not None
    fields = {"csrf_token": str(token["value"]), "version": "0", "change": "set", "value": "nonsense"}

    answered = client.post(f"{shop.path}/approval-rule.price", data=fields)

    assert alert_of(answered)[0] == 400
    assert maker_of(soup(answered.text))["column"] == ""


def test_a_box_ticked_unticked_and_ticked_again_is_saved_each_time(site: Site, client: TestClient):
    shop = Shop(site, {})

    for ticked in ({"any-delete": "change"}, {}, {"any-delete": "change"}):
        saved = save_choices(client, page(client, shop.path), ticked)
        assert saved.status_code == 303, alert_of(saved)

    assert boxes_of(page(client, shop.path))["Every delete"] == (True, False, "the change")


def test_each_box_is_drawn_at_its_own_size_beside_its_label(shop: Shop, client: TestClient):
    ticks = page(client, shop.path).select(".tick > #box-any-delete")

    assert len(ticks) == 1
    assert re.search(r"\n\.tick input \{\s+width: auto;", client.get("/static/fcon.css").text)


def test_saving_the_boxes_unchanged_says_nothing_was_saved(shop: Shop, client: TestClient):
    saved = save_choices(client, page(client, shop.path), {})

    assert (saved.status_code, saved.headers["location"]) == (303, shop.path)
    assert words(page(client, saved.headers["location"]), "main > .notice") == []
    assert shop.site.audited("fcon.operator_setting") == []


@pytest.mark.parametrize(("condition", "value"), [("change-percent", "abc"), ("change-percent", ""), ("below", "1,5")])
def test_a_value_that_is_no_number_is_told_beside_its_field(shop: Shop, client: TestClient, condition: str, value: str):
    answered = client.get(f"{shop.path}?{urlencode({'column': 'amount', 'condition': condition, 'value': value})}")

    shown = soup(answered.text)
    field = shown.select_one("#rule-value")
    assert (answered.status_code, words(shown, "#rule-value-problem")) == (400, ["The value is a number, such as 30."])
    assert field is not None and "rule-value-problem" in str(field["aria-describedby"]).split()
    assert words(shown, "[role=alert]") == []
