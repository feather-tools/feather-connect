"""The Routes pages through the whole app, signed in (dashboard-pages, #174).

The routes, a route's deliveries, set-aside records and settings for an operator, refused for a
viewer; pause, resume, switch, set, send again and dismiss, each answered with a redirect back or
with the page and the refusal's text; nothing done twice for a second press, and nothing of
another person's overwritten.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from delivery_kit import UNKNOWN, answer, fail, try_again
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, text_of, words
from server_kit import Ledger, a_catalog, an_order

from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.delivery import listing
from fcon_server.pages import with_breaks
from fcon_server.store.context import Context
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

HTML = "<b>1002</b>"
SINCE_READ = "Someone else changed the {} since it was read: here it is as it is now."
# The columns of the routes' list, after the route's name.
DATASET, DESTINATION, STATE, WAITING, HOLDS, FAILED, SET_ASIDE, LAST = range(1, 9)


@dataclass(frozen=True)
class Shop:
    """The site with a route `erp`, through the connection "erp", and its dataset of orders by day."""

    site: Site
    ledger: Ledger
    name: str

    @property
    def path(self) -> str:
        return f"/routes/{self.name}"

    def set(self, setting: str, value: str) -> None:
        """Another operator's change."""
        caller = self.site.as_role(Role.OPERATOR)
        set_setting(self.site.store, caller, self.name, setting, value, protected=False, kind=Kind.ROUTE)

    def refused_order(self) -> UUID:
        """Orders 1001 and `HTML` delivered, the second refused and set aside; gives the delivery."""
        delivery_id = self.ledger.seal(an_order(1001), {**an_order(1), "order_id": HTML})
        answer(self.ledger, delivery_id, HTML, reason=f"{UNKNOWN} <i>")
        return delivery_id

    def changes(self, table: str) -> int:
        """How many changes of the table's rows olive made."""
        return len([each for each in self.site.audited(table) if each[1] == "update"])


def a_shop(site: Site, context: Context | None = None) -> Shop:
    """The route and its dataset, in the pages' tenant or another."""
    context = context or site.context
    destination = {"destination": {"class": "shop.Erp", "connection": "erp"}}
    dataset_id, routes = a_catalog(site.store, context, {"erp": destination})
    ledger = Ledger(site.store, context, dataset_id, routes["erp"])
    return Shop(site, ledger, ledger.run(lambda tx: listing.route_name(tx, routes["erp"])))


def set_aside_at_read(shop: Shop, key: str = "1009", dataset_id: UUID | None = None) -> None:
    """An order of the shop's dataset, or of another, set aside as it was read."""
    place = {"dataset_id": dataset_id or shop.ledger.dataset_id, "key": key, "block_number": 0, "row_index": 0}
    why = {"reason_kind": "invalid", "reason": "no date", "state": "open"}
    shop.ledger.run(lambda tx: tx.insert(SET_ASIDE_RECORD, place | why))


@pytest.fixture
def shop(empty_database_url: str) -> Shop:
    return a_shop(a_site(empty_database_url))


@pytest.fixture
def client(shop: Shop) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(shop.site) as client:
        yield client


# -- the routes --------------------------------------------------------------------------------


def test_the_routes_show_how_each_stands_its_open_work_and_its_last_delivery(shop: Shop, client: TestClient):
    shop.refused_order()

    shown = page(client, "/routes")

    listed = row(shown, shop.name)
    assert listed[DATASET] == f"{shop.name.split('.')[0]}.orders"
    assert (listed[DESTINATION], listed[STATE]) == ("erp", "on")
    assert (listed[WAITING], listed[HOLDS], listed[FAILED], listed[SET_ASIDE]) == ("0", "0", "0", "1")
    assert listed[LAST].endswith("UTC applied")
    assert words(shown, ".sidebar [aria-current=page]") == ["Routes"]
    assert [str(each["href"]) for each in shown.select("td.number a")] == [f"{shop.path}/set-aside?state=open"]


def test_a_routes_name_breaks_after_its_dots_and_dashes_first():
    assert with_breaks("shop-1.orders_<b>/x") == "shop-<wbr>1.<wbr>orders_<wbr>&lt;b&gt;/<wbr>x"


def test_only_the_names_of_the_routes_table_may_break_within_a_word(shop: Shop, client: TestClient):
    shown = page(client, "/routes")

    assert words(shown, "tbody .long") == row(shown, shop.name)[: DESTINATION + 1]
    stylesheet = client.get("/static/fcon.css").text
    assert [rule for rule in re.findall(r"([^{}]*)\{[^}]*overflow-wrap: anywhere", stylesheet) if ".wide" in rule] == []


def test_the_routes_say_where_the_records_set_aside_as_they_were_read_are(shop: Shop, client: TestClient):
    set_aside_at_read(shop)
    unsent, _ = a_catalog(shop.site.store, shop.site.context, {})
    set_aside_at_read(shop, "1010", unsent)

    shown = page(client, "/routes")

    dataset = shop.name.split(".")[0] + ".orders"
    [sent] = shown.select("#set-aside-at-read a")
    assert (text_of(sent), sent["href"]) == (dataset, f"{shop.path}/set-aside?state=open")
    listed = words(shown, "#set-aside-at-read li")
    assert f"{dataset} : 1" in listed
    assert [each.endswith(": 1, which no route sends") for each in listed].count(True) == 1
    assert row(shown, shop.name)[SET_ASIDE] == "0"
    assert not page(client, f"{shop.path}/settings").select("#set-aside-at-read")


def test_a_destination_without_a_connection_shows_its_connectors_name(shop: Shop, client: TestClient):
    folder = {"destination": {"class": "fcon_files.CsvFolder"}}
    a_catalog(shop.site.store, shop.site.context, {"report": folder, "nowhere": {}})

    shown = page(client, "/routes")

    [report, nowhere] = [each for each in words(shown, "tbody th") if not each.endswith(".erp")][::-1]
    assert (row(shown, report)[DESTINATION], row(shown, nowhere)[DESTINATION]) == ("CsvFolder", "")
    route = page(client, f"/routes/{report}")
    assert fact(route, "Destination") == "CsvFolder"
    assert not route.select("a[href^='/connections/']")


def test_an_address_no_route_can_have_shows_the_first_page(shop: Shop, client: TestClient):
    assert words(page(client, "/routes?after=%00"), "tbody th") == [shop.name]


def test_the_routes_are_25_a_page_by_name(shop: Shop, client: TestClient):
    names = [f"r{number:02d}" for number in range(26)]
    a_catalog(shop.site.store, shop.site.context, {name: {} for name in names})

    first = page(client, "/routes")
    [following] = first.select(".paging a")
    second = page(client, str(following["href"]))

    assert (len(first.select("tbody tr")), len(second.select("tbody tr"))) == (25, 2)
    assert words(second, ".paging a") == ["First routes"]


def test_an_address_with_a_nul_is_the_first_page_or_not_found(shop: Shop, client: TestClient):
    shop.refused_order()

    assert words(page(client, "/routes?after=%00"), "tbody th") == [shop.name]
    assert len(page(client, f"{shop.path}?error=%00&state=%00&before=%00").select(".deliveries tbody tr")) == 1
    for path in ("/routes/x%00", "/routes/x%00/set-aside", "/routes/x%00/settings", "/routes/x%00/what-waits"):
        assert client.get(path).status_code == 404, path


def test_with_no_route_the_page_says_so(empty_database_url: str):
    with signed_in(a_site(empty_database_url)) as client:
        assert "No route yet." in words(page(client, "/routes"), "main p")[0]


def test_a_viewer_is_refused_every_page_and_form(shop: Shop):
    shop.refused_order()
    with signed_in(shop.site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None
        for path in ("/routes", shop.path, f"{shop.path}/set-aside", f"{shop.path}/settings"):
            assert viewer.get(path).status_code == 403
        record = f"set-aside/{shop.ledger.route_id}"
        for path in ("pause", "resume", "switch", "settings/tries", f"{record}/send-again", f"{record}/dismiss"):
            fields = {"version": "0", "length": "1h", "to": "off", "change": "set", "value": "8", "reason": "why"}
            answered = viewer.post(f"{shop.path}/{path}", data={"csrf_token": str(token["value"]), **fields})
            assert answered.status_code == 403, path

    refusals = {each[2] for each in shop.site.audited("fcon.tenant") if each[1] == "refused"}
    assert refusals >= {"not allowed to change settings", "not allowed to send set-aside records again or dismiss them"}
    assert shop.site.audited("fcon.operator_setting") == []


def test_another_tenants_route_is_not_found(shop: Shop, client: TestClient):
    elsewhere = replace(shop.site.context, tenant_id="another")
    with psycopg.connect(shop.site.url) as connection:
        connection.execute(
            "INSERT INTO fcon.tenant (tenant_id, kind, created_at, created_by, updated_at, updated_by, row_version)"
            " VALUES ('another', 'production', now(), 'system:test', now(), 'system:test', 1)"
        )
    other = a_shop(shop.site, elsewhere)

    for path in ("", "/set-aside", "/settings"):
        assert client.get(f"{other.path}{path}").status_code == 404
    assert other.name not in client.get("/routes").text


# -- a route -----------------------------------------------------------------------------------


def test_a_route_shows_its_place_and_its_deliveries_newest_first(shop: Shop, client: TestClient):
    shop.refused_order()
    shop.ledger.seal(an_order(1003, day="2026-10-19"))

    shown = page(client, shop.path)

    assert words(shown, ".tabs [aria-current=page]") == ["Deliveries"]
    assert (fact(shown, "State"), fact(shown, "Set by"), fact(shown, "Write mode")) == ("on", "default", "upsert")
    rows = [[text_of(each) for each in line.select("td")] for line in shown.select(".deliveries tbody tr")]
    assert rows == [
        ["19 Oct 2026", "1", "live", "waiting", "0", "0", "0", "0", "0"],
        ["18 Oct 2026", "1", "live", "applied", "1", "1", "1", "0", "1"],
    ]


def test_the_failed_deliveries_are_grouped_by_error_and_listed_by_it(shop: Shop, client: TestClient):
    down = "the warehouse <did> not answer"
    for number, message in ((18, down), (19, down), (20, "no stock")):
        fail(shop.ledger, shop.ledger.seal(an_order(number, day=f"2026-10-{number}")), message)

    shown = page(client, shop.path)
    these = shown.select_one(".failures tbody tr a")
    assert these is not None
    narrowed = page(client, str(these["href"]))

    assert [[text_of(each) for each in line.select("th, .number")] for line in shown.select(".failures tbody tr")] == [
        [f"{down} lasting", "2", "0"],
        ["no stock lasting", "1", "0"],
    ]
    assert len(narrowed.select(".deliveries tbody tr")) == 2
    assert down in words(narrowed, ".only-error")[0]
    assert "One error" in words(page(client, f"{shop.path}?error=nothing"), ".only-error")[0]


def test_a_delivery_being_tried_again_is_counted_and_shown_so(shop: Shop, client: TestClient):
    delivery_id = shop.ledger.seal(an_order(18, day="2026-10-18"))
    try_again(shop.ledger, delivery_id, "timed out")

    shown = page(client, shop.path)

    assert words(shown, ".failures caption") == ["Failed and retrying deliveries by error"]
    assert [[text_of(each) for each in line.select("th, .number")] for line in shown.select(".failures tbody tr")] == [
        ["timed out passing", "0", "1"],
    ]
    [state] = [text_of(each) for each in shown.select(".deliveries tbody td") if "retrying" in text_of(each)]
    assert state.startswith("retrying Retrying: try 1 of 6, last error: timed out, next try at ")


def test_an_error_nobody_kept_is_named_so(shop: Shop, client: TestClient):
    fail(shop.ledger, shop.ledger.seal(an_order(1001)), "")

    shown = page(client, shop.path)

    assert words(shown, ".failures tbody th") == ["No error was kept. lasting"]


def test_the_deliveries_are_narrowed_to_a_state_and_paged(
    shop: Shop, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("fcon_server.delivery.browsing.PAGE", 1)
    for day in (18, 19):
        shop.ledger.seal(an_order(day, day=f"2026-10-{day}"))

    first = page(client, f"{shop.path}?state=waiting")
    [older] = first.select(".paging a")
    second = page(client, str(older["href"]))

    assert words(first, ".deliveries td")[0] == "19 Oct 2026"
    assert words(second, ".deliveries td")[0] == "18 Oct 2026"
    assert words(second, ".paging a") == ["Newest"]
    assert words(page(client, f"{shop.path}?state=failed"), "section p") == ["No delivery matches."]
    assert words(second, "option[selected]") == ["1 hour", "waiting"]


# -- pause, resume and switch ------------------------------------------------------------------


@pytest.mark.parametrize(("length", "hours"), [("1h", 1), ("4h", 4), ("1d", 24), ("7d", 168)])
def test_a_route_is_paused_for_a_time_and_resumed(shop: Shop, client: TestClient, length: str, hours: int):
    before = datetime.now(UTC)
    form = form_of(page(client, shop.path), "Pause")
    sent = {str(each["name"]): str(each["value"]) for each in form.select("input")}
    paused = client.post(str(form["action"]), data={**sent, "length": length})
    shown = page(client, paused.headers["location"])
    [notice] = words(shown, ".notice")
    until = datetime.strptime(notice.split("until ")[1], "%Y-%m-%d %H:%M:%S UTC.").replace(tzinfo=UTC)
    listed = row(page(client, "/routes"), shop.name)[STATE]
    resumed = press(client, shown, "Resume")
    after = page(client, resumed.headers["location"])

    assert timedelta(0) <= until - (before + timedelta(hours=hours)) < timedelta(minutes=2)
    assert fact(shown, "State").startswith("paused until ") and listed.startswith("paused until ")
    assert fact(shown, "Set by").startswith("operator: olive, ")
    assert (words(after, ".notice"), fact(after, "State")) == ([f"{shop.name} is not paused."], "on")


def test_a_pause_of_another_length_is_refused(shop: Shop, client: TestClient):
    form = form_of(page(client, shop.path), "Pause")
    sent = {str(each["name"]): str(each["value"]) for each in form.select("input")}

    assert client.post(str(form["action"]), data={**sent, "length": "9y"}).status_code == 422
    assert shop.site.audited("fcon.operator_setting") == []


def test_a_second_press_of_the_switch_changes_nothing_more(shop: Shop, client: TestClient):
    read = page(client, shop.path)

    answers = [press(client, read, "Switch off") for _ in range(2)]

    assert [each.status_code for each in answers] == [303, 303]
    shown = page(client, answers[0].headers["location"])
    assert (words(shown, ".notice"), fact(shown, "State")) == ([f"{shop.name} is switched off."], "off")
    assert "every slice" in " ".join(words(shown, ".actions .detail"))
    assert [each[1] for each in shop.site.audited("fcon.operator_setting")] == ["insert"]


def test_a_route_switched_on_starts_again(shop: Shop, client: TestClient):
    shop.ledger.seal(an_order(1001))
    press(client, page(client, shop.path), "Switch off")

    answered = press(client, page(client, shop.path), "Switch on")

    shown = page(client, answered.headers["location"])
    assert (fact(shown, "State"), words(shown, ".deliveries td")[2]) == ("on", "starting")


def test_a_switch_read_before_someone_elses_is_refused(shop: Shop, client: TestClient):
    read = page(client, shop.path)
    shop.set("on", "off")
    shop.set("on", "on")

    assert alert_of(press(client, read, "Switch off")) == (409, SINCE_READ.format("route"))


def test_a_protected_environment_asks_a_reason_for_each_form(shop: Shop):
    with signed_in(shop.site, protected=True) as client:
        read = page(client, shop.path)
        assert len(read.select(".actions input[name=reason]")) == 2

        refused = alert_of(press(client, read, "Switch off"))
        done = press(client, read, "Switch off", reason="the ERP is down")

    assert refused[0] == 400 and "needs a reason" in refused[1]
    assert done.status_code == 303
    assert [each[1:] for each in shop.site.audited("fcon.operator_setting")][-1] == ("insert", "the ERP is down")


# -- the set-aside records ---------------------------------------------------------------------


def test_a_set_aside_record_is_sent_again_once(shop: Shop, client: TestClient):
    shop.refused_order()
    read = page(client, f"{shop.path}/set-aside?state=open")
    listed = row(read, HTML)

    answers = [press(client, read, f"Send again {HTML}") for _ in range(2)]

    assert listed[1:3] == ["18 Oct 2026", f"refused {UNKNOWN} <i>"]
    [location] = {each.headers["location"] for each in answers}
    assert location.startswith(f"{shop.path}/set-aside?state=open&done=sent-again&record=")
    shown = page(client, location)
    assert words(shown, ".notice") == [f"Record {HTML} is being sent again, in a delivery of its own."]
    after = row(page(client, f"{shop.path}/set-aside"), HTML)
    assert (after[4], after[5]) == ("being sent again", "")
    assert len(shop.ledger.deliveries()) == 2


def test_a_set_aside_record_is_dismissed_with_a_reason(shop: Shop, client: TestClient):
    shop.refused_order()
    read = page(client, f"{shop.path}/set-aside")

    asked = press(client, read, f"Dismiss {HTML}")
    done = press(client, read, f"Dismiss {HTML}", reason="a test order")

    assert alert_of(asked) == (400, "Dismissing a set-aside record needs a reason.")
    shown = page(client, done.headers["location"])
    assert words(shown, ".notice") == [f"Record {HTML} is dismissed."]
    assert row(shown, HTML)[2] == f"refused {UNKNOWN} <i>"
    assert row(shown, HTML)[4] == "dismissed by olive: a test order"


def test_a_deliverys_set_aside_records_count_while_they_are_open(shop: Shop, client: TestClient):
    shop.refused_order()
    counted: list[str] = []
    for _ in ("open", "dismissed"):
        [line] = page(client, shop.path).select(".deliveries tbody tr")
        delivery = page(client, str(line.select("th a")[0]["href"]))
        counted += [text_of(line.select(".number")[2]), fact(delivery, "Set aside")]
        if len(counted) == 2:
            press(client, page(client, f"{shop.path}/set-aside"), f"Dismiss {HTML}", reason="a test order")

    assert counted == ["1", "1", "0", "0"]


@pytest.mark.parametrize("record", ["", "&record=no-id", "&record=00000000-0000-0000-0000-000000000001"])
def test_an_address_alone_says_nothing_was_done(shop: Shop, client: TestClient, record: str):
    assert not page(client, f"{shop.path}/set-aside?done=dismissed{record}").select(".notice")


def test_a_record_someone_else_dismissed_is_shown_as_it_is(shop: Shop, client: TestClient):
    shop.refused_order()
    read = page(client, f"{shop.path}/set-aside")
    press(client, read, f"Dismiss {HTML}", reason="a test order")

    answered = press(client, read, f"Send again {HTML}")

    assert alert_of(answered) == (409, SINCE_READ.format("record"))
    assert row(soup(answered.text), HTML)[4].startswith("dismissed")


def test_a_closed_record_is_not_sent_again(shop: Shop, client: TestClient):
    shop.refused_order()
    read = page(client, f"{shop.path}/set-aside")
    press(client, read, f"Dismiss {HTML}", reason="a test order")

    answered = press(client, read, f"Send again {HTML}", version="2")

    assert answered.status_code == 409 and "dismissed, not open" in alert_of(answered)[1]


def test_a_record_set_aside_as_it_was_read_can_only_be_dismissed(shop: Shop, client: TestClient):
    set_aside_at_read(shop)

    shown = page(client, f"{shop.path}/set-aside")

    assert words(shown, ".set-aside button") == ["Dismiss 1009"]
    assert row(shown, "1009")[1] == ""


def test_a_protected_environment_asks_why_a_record_is_sent_again(shop: Shop):
    shop.refused_order()
    with signed_in(shop.site, protected=True) as client:
        read = page(client, f"{shop.path}/set-aside")
        refused = press(client, read, f"Send again {HTML}")
        done = press(client, read, f"Send again {HTML}", reason="the product is known now")

    assert (refused.status_code, done.status_code) == (400, 303)
    assert shop.site.audited("fcon.set_aside_record")[-1][1:] == ("update", "the product is known now")


def test_the_set_aside_records_are_paged_and_a_form_comes_back_to_its_page(
    shop: Shop, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("fcon_server.delivery.browsing.PAGE", 1)
    answer(shop.ledger, shop.ledger.seal(an_order(1001), an_order(1002)), "1001", "1002")

    first = page(client, f"{shop.path}/set-aside")
    [older] = first.select(".paging a")
    second = page(client, str(older["href"]))
    [key] = words(second, ".set-aside tbody th")
    done = press(client, second, f"Dismiss {key}", reason="a test order")

    assert words(second, ".paging a") == ["Newest"]
    assert words(page(client, done.headers["location"]), ".set-aside tbody th") == [key]
    assert words(page(client, f"{shop.path}/set-aside?state=resolved"), "main p") == ["No record set aside matches."]


def test_a_record_that_is_not_there_is_not_found(shop: Shop, client: TestClient):
    shop.refused_order()
    form = form_of(page(client, f"{shop.path}/set-aside"), f"Send again {HTML}")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    for record in (str(shop.ledger.route_id), "not-an-id"):
        assert client.post(f"{shop.path}/set-aside/{record}/send-again", data=sent).status_code == 404


# -- the settings ------------------------------------------------------------------------------


def test_a_setting_is_changed_and_given_back(shop: Shop, client: TestClient):
    path = f"{shop.path}/settings"
    saved = press(client, page(client, f"{path}?edit=tries"), "Save", value="8")
    changed = page(client, saved.headers["location"])
    cleared = press(client, changed, "Use the default for tries")
    after = page(client, cleared.headers["location"])

    assert row(changed, "tries")[1:3][0] == "8 The default: 6"
    assert row(changed, "tries")[2].startswith("operator: olive, ")
    assert words(changed, ".notice") == ["Saved the change to tries."]
    assert row(after, "tries")[1:3] == ["6", "default"]


def test_a_value_that_is_not_one_is_refused_and_its_form_open_again(shop: Shop, client: TestClient):
    answered = press(client, page(client, f"{shop.path}/settings?edit=tries"), "Save", value="many")

    status, text = alert_of(answered)
    field = soup(answered.text).select_one("#edit-value")
    assert (status, field is not None and field["value"]) == (400, "many")
    assert "'many' is not a tries" in text


def test_the_second_of_two_operators_changes_is_refused(shop: Shop, client: TestClient):
    read = page(client, f"{shop.path}/settings?edit=tries")
    shop.set("tries", "10")

    answered = press(client, read, "Save", value="8")

    assert alert_of(answered) == (409, SINCE_READ.format("tries"))
    assert row(soup(answered.text), "tries")[1] == "10 The default: 6"


def test_the_settings_of_approval_are_shown_and_not_changed_here(shop: Shop, client: TestClient):
    shop.set("approval-rule.price", "amount change > 30%")
    shown = page(client, f"{shop.path}/settings")

    names = words(shown, "tbody th")
    editable = {str(each["href"]).split("edit=")[1] for each in shown.select(".changes a")}
    assert {"approval", "approval-group", "mass-delete-share", "approval-rule.price"} <= set(names) - editable
    assert "on" not in names
    assert {"tries", "paused-until", "hold-alert-after", "batch-size"} <= editable


@pytest.mark.parametrize("setting", ["approval", "approval-rule.price", "on", "nonsense", "write-mode"])
def test_a_setting_not_changed_here_is_not_found(shop: Shop, client: TestClient, setting: str):
    form = form_of(page(client, f"{shop.path}/settings?edit=tries"), "Save")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    assert client.post(f"{shop.path}/settings/{setting}", data=sent).status_code == 404


def test_a_list_asked_for_past_its_end_says_so_and_leads_back(shop: Shop, client: TestClient):
    shown = page(client, "/routes?after=zzz<b>")

    assert "No route comes after zzz<b>." in words(shown, "main p")
    assert words(shown, ".paging a") == ["First routes"]
