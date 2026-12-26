"""A route's What waits page through the whole app, signed in (dashboard-pages, #188).

The mode, the group, the mass-delete limits and the rules in force, each with its source; a value
tried before it is saved, which writes nothing; set, switched off and reset, with the refusals.
"""

from collections.abc import Iterator

import psycopg
import pytest
from bs4 import BeautifulSoup
from data_kit import define_also
from fastapi.testclient import TestClient
from gate_kit import DAY, PRICE_MOVES, prices
from pages_kit import Site, a_site, alert_of, form_of, page, press, row, signed_in, words
from server_kit import Ledger, a_catalog

from fcon_server.catalog.known_settings import Kind, UnknownSettingError
from fcon_server.catalog.operator_settings import clear_setting, set_setting
from fcon_server.delivery import listing, trying
from fcon_server.users.rights import Role
from fcon_server.waits_views import refused_text

pytestmark = pytest.mark.database

REQUIRED = {"rules": ["price-moves"], "mass_delete": True}


class Shop:
    """The site with one route "shop" whose flow asks for a person when a price moves over 30%."""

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
    asked = "&".join(f"{name}={value.replace('%', '%25').replace(' ', '+')}" for name, value in fields.items())
    return page(client, f"{shop.path}?{asked}")


# -- what is shown -----------------------------------------------------------------------------


def test_the_page_shows_what_waits_where_each_value_is_from_and_what_it_would_have_held(shop: Shop, client: TestClient):
    shop.set("approval-rule.dear", "amount above 150")
    two_moves(shop)

    shown = page(client, shop.path)

    assert words(shown, ".tabs [aria-current=page]") == ["What waits"]
    assert row(shown, "Mode")[1:3] == ["exceptions what a rule or the mass-delete limits hold", "default"]
    assert row(shown, "Group")[1:3] == ["slice a delivery is of one slice", "default"]
    assert row(shown, "price-moves")[1:4] == ["amount moves over 30%", "code", "1"]
    dear = row(shown, "dear")
    assert (dear[1], dear[3]) == ("amount above 150", "1")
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

    assert row(shown, "price-moves required by the flow")[1] == "amount moves over 30%"
    assert row(shown, "Number limit required by the flow")[1].startswith("100 ")
    assert [each for each in words(shown, "main button") if each.startswith("Switch off")] == []


def test_an_operators_value_that_no_longer_applies_is_told_and_can_be_dropped(site: Site, client: TestClient):
    shop = Shop(site, {"approval-rule.is-odd": "flow code", **PRICE_MOVES})
    shop.set("approval-rule.is-odd", "flow code, hold delivery")
    shop.set("approval-rule.price-moves", "amount moves over 50%")
    with shop.site.store.transaction(shop.site.context) as tx:
        tx.execute(
            """UPDATE fcon.catalog_definition SET definition = definition
                || '{"settings": {"approval-rule.price-moves": "amount moves over 30%%"},
                     "approval_required": {"rules": ["price-moves"], "mass_delete": false}}'::jsonb
            WHERE tenant_id = %(tenant_id)s AND name = %(name)s""",
            {"name": shop.name},
        )

    shown = page(client, shop.path)

    assert (
        "The operator's amount moves over 50% asks for less than the flow now requires"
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

    shown = try_value(client, shop, rule="price", value="amount moves over 30%")

    assert tried(shown) == [
        "'amount moves over 30%' would have held 1 change of the last 7 days. Nothing is saved yet."
    ]
    assert site.audited("fcon.operator_setting") == []
    saved = press(client, shown, "Save price")
    assert (saved.status_code, saved.headers["location"]) == (303, f"{shop.path}?changed=approval-rule.price")
    after = page(client, saved.headers["location"])
    assert words(after, ".notice") == ["Saved the change to the rule price."]
    assert (row(after, "price")[1], row(after, "price")[3]) == ("amount moves over 30%", "1")


def test_a_rule_once_removed_is_added_again(site: Site, client: TestClient):
    shop = Shop(site, {})
    shop.set("approval-rule.price", "any new")
    removed = press(client, page(client, shop.path), "Remove the rule price")
    assert "No rule yet." in " ".join(words(page(client, removed.headers["location"]), "section p"))

    saved = press(client, try_value(client, shop, rule="price", value="any update"), "Save price")

    assert saved.status_code == 303
    assert row(page(client, shop.path), "price")[1] == "any update"


def test_a_rule_is_edited_switched_off_and_given_back(shop: Shop, client: TestClient):
    opened = page(client, f"{shop.path}?edit=approval-rule.price-moves")
    [field] = opened.select("td input[name=value]")
    assert field["value"] == "amount moves over 30%"
    assert tried(opened) == []

    shown = try_value(client, shop, edit="approval-rule.price-moves", value="amount moves over 20%")
    saved = press(client, shown, "Save price-moves")
    changed = page(client, saved.headers["location"])
    assert row(changed, "price-moves")[1] == "amount moves over 20% The code's own: amount moves over 30%"

    off = page(client, press(client, changed, "Switch off price-moves").headers["location"])
    assert row(off, "price-moves")[1].startswith("off")
    assert row(off, "price-moves")[3] == ""

    back = page(client, press(client, off, "Use the code's value for price-moves").headers["location"])
    assert row(back, "price-moves")[1:3] == ["amount moves over 30%", "code"]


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

    shown = try_value(client, shop, rule="price", value="amount changes")

    assert "2 changes could not be compared: what was there before is no longer known." in tried(shown)[0]
    assert row(shown, "price-moves")[3] == "0 2 not compared"


def test_the_flows_own_check_says_how_it_is_counted_or_that_it_is_not_known(site: Site, client: TestClient):
    shop = Shop(site, {"approval-rule.is-odd": "flow code", "approval": "never"})

    shown = try_value(client, shop, edit="approval-rule.is-odd", value="flow code")

    assert row(shown, "is-odd")[3] == "not known"
    [said] = tried(shown)
    assert said.startswith("How many changes the flow's own check would have matched is not known")
    assert said.endswith("it was not asked in the last 7 days. Nothing is saved yet.")


@pytest.mark.parametrize("mode", ["never", "watch"])
def test_in_a_mode_that_holds_little_the_page_says_what_would_match(site: Site, client: TestClient, mode: str):
    shop = Shop(
        site, {**PRICE_MOVES, "approval": mode}, approval_required={"rules": ["price-moves"], "mass_delete": False}
    )
    two_moves(shop)

    shown = try_value(client, shop, rule="dear", value="amount above 150")
    required = try_value(client, shop, edit="approval-rule.price-moves", value="amount moves over 10%")

    assert words(shown, ".note") == [
        (
            f"In the mode {mode} only a rule or a limit the flow requires makes anything wait:"
            " the counts of the others are what they would match."
        )
    ]
    assert tried(shown)[0].startswith("'amount above 150' would have matched 1 change")
    assert tried(required)[0].startswith("'amount moves over 10%' would have held 1 change")
    assert "These limits would have matched none of the changes of the last 7 days." in words(shown, "section p")
    assert "this route sent would have been matched," in " ".join(words(shown, "main > p"))


def test_a_route_without_a_rule_in_such_a_mode_says_a_new_one_holds_nothing(site: Site, client: TestClient):
    shown = page(client, Shop(site, {"approval": "never"}).path)

    assert "No rule yet. One added below holds nothing in the mode never." in words(shown, "section p")


def test_a_rule_about_a_field_nothing_sends_says_so(shop: Shop, client: TestClient):
    two_moves(shop)

    shown = try_value(client, shop, rule="price", value="AMOUNT moves over 5.00")
    press(client, shown, "Save price")

    assert "none of the changes of the last 7 days. No change read sends its field: check its name." in tried(shown)[0]
    assert row(page(client, shop.path), "price")[1] == "AMOUNT moves over 5.00 No change read sends its field"
    assert row(shown, "price-moves")[1] == "amount moves over 30%"


def test_a_limit_on_personal_data_gives_no_count_to_one_who_may_not_see_it(shop: Shop, client: TestClient):
    define_also(shop.ledger, personal=["customer"])
    shop.set("approval-rule.new", "any new")
    two_moves(shop)

    shown = try_value(client, shop, rule="price", value="amount above 150")

    assert row(shown, "price-moves")[3] == "not shown"
    assert row(shown, "new")[3] == "2"
    assert tried(shown)[0].startswith(
        "How many changes it would have held is not shown: the dataset has personal fields"
    )
    assert "one limit after another would tell their values" in " ".join(words(shown, "main > p"))
    assert press(client, shown, "Save price").status_code == 303


def test_a_reader_of_personal_data_has_every_count(shop: Shop):
    define_also(shop.ledger, personal=["customer"])
    two_moves(shop)
    with psycopg.connect(shop.site.url) as connection:
        connection.execute("UPDATE fcon.user SET is_personal_data_reader = true WHERE name = 'olive'")

    with signed_in(shop.site) as client:
        shown = try_value(client, shop, rule="price", value="amount above 150")

    assert (row(shown, "price-moves")[3], tried(shown)[0][:46]) == (
        "1",
        "'amount above 150' would have held 1 change of",
    )


# -- what is refused ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        ("edit=approval-rule.price-moves&value=price+goes+up", "is one of 'price moves over 30%'"),
        (
            "edit=approval-rule.price-moves&value=amount+moves+over+50%25",
            "the flow requires at least 'amount moves over 30%'",
        ),
        ("rule=Price!&value=any+new", "A rule's name is a letter, then up to 63 of a-z, 0-9 and -"),
        ("rule=price&value=", "The rule price cannot be '': it is one of"),
        ("edit=mass-delete-number&value=x", "The number limit cannot be 'x': it is a whole number from 0 up, or none."),
        ("edit=mass-delete-number&value=500", "The number limit cannot be '500': the flow requires at least"),
        ("rule=x&value=a" + "+" * 5000, "The rule x cannot be"),
        ("rule=x&value=flow+code", "The flow has no precondition x: give another rule, or off."),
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
    shown = try_value(client, shop, rule="price", value="any new")
    shop.set("approval-rule.price", "any delete")

    status, alert = alert_of(press(client, shown, "Save price"))

    assert (status, "changed the rule price since it was read" in alert) == (409, True)
    assert row(page(client, shop.path), "price")[1] == "any delete"


def test_a_protected_environment_asks_why(shop: Shop):
    with signed_in(shop.site, protected=True) as client:
        shown = try_value(client, shop, rule="price", value="any new")
        refused = press(client, shown, "Save price")
        assert alert_of(refused)[0] == 400
        assert "any new&#39; would have held" in refused.text  # tried again, to give the reason
        saved = press(client, shown, "Save price", reason="prices jumped")

    assert saved.status_code == 303
    assert shop.site.audited("fcon.operator_setting")[-1][1:] == ("insert", "prices jumped")


def test_names_and_values_are_escaped(shop: Shop, client: TestClient):
    shop.set("approval-group", "<b>dept</b>")

    answered = client.get(f"{shop.path}?rule=price&value=<script>alert(1)</script>")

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
