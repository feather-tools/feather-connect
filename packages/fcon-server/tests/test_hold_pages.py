"""The Holds pages: the list, a hold with its groups and changes, what a decision will do, and the decision (approvals)."""

from collections.abc import Generator
from dataclasses import replace
from uuid import UUID

import psycopg
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from gate_kit import (
    DAY,
    NO_LIMITS,
    OVER_TWO,
    PRICE_MOVES,
    NewRoute,
    Shop,
    approver,
    deliver,
    deliver_all,
    new_route,
    prices,
    waiting,
    waiting_holds,
)
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, fact, page, row, signed_in, soup, text_of, words
from server_kit import Ledger, an_order

from fcon_sdk.core.gate_judging import group_digest
from fcon_server.dashboard import hold_list, hold_review
from fcon_server.delivery import deciding, hold_changes, hold_facts
from fcon_server.delivery.parts import waiting_of
from fcon_server.delivery.routes import route as route_of
from fcon_server.delivery.starting import start_route
from fcon_server.hold_pages import DECIDED_ALREADY, DELETES_NOT_TICKED, NOT_IN_IT, NOTHING_TICKED

pytestmark = pytest.mark.database

BY_DEPARTMENT = {**PRICE_MOVES, **NO_LIMITS, "approval-group": "department"}
CHANGED = "Someone else changed the hold since it was read: here it is as it is now."


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """The site: "olive" an approver who may see personal data; "ann", an administrator, none; "vera", a viewer, given the right."""
    made = a_site(empty_database_url)
    with psycopg.connect(empty_database_url) as connection:
        connection.execute("UPDATE fcon.user SET is_hold_approver = true WHERE name IN ('olive', 'vera')")
        connection.execute("UPDATE fcon.user SET is_personal_data_reader = true WHERE name = 'olive'")
    return made


@pytest.fixture
def client(site: Site) -> Generator[TestClient]:
    with signed_in(site) as client:
        yield client


@pytest.fixture
def route(site: Site) -> NewRoute:
    return new_route(site.store, site.context)


def path_of(orders: Ledger) -> str:
    """The page of the route's one hold."""
    [hold_id] = waiting_holds(orders)
    return f"/holds/{hold_id}"


def three_moves(route: NewRoute, **items: object) -> Ledger:
    """A hold of orders 1001, 1002 and 1003, moved by 50%, 200% and 100%; the first two dairy, the last bakery."""
    orders = route(BY_DEPARTMENT, **items)
    records = [
        {**an_order(1001, amount="15.00"), "department": "dairy"},
        {**an_order(1002, amount="30.00"), "department": "dairy"},
        {**an_order(1003, amount="20.00"), "department": "bakery"},
        {**an_order(1004), "department": "bakery"},
    ]
    deliver(orders, Shop(has={f"{each}#0": {"amount": "10.00"} for each in range(1001, 1005)}), *records)
    return orders


def a_price_and_deletes(route: NewRoute) -> tuple[Shop, Ledger]:
    """A hold of a price too low for order 1001 and the deletes of 1002 and 1003."""
    shop = Shop()
    orders = route({"approval-rule.low": "amount below 1.00", "approval-rule.gone": "any delete", **NO_LIMITS})
    deliver(orders, shop, *(an_order(each) for each in (1001, 1002, 1003)))
    shop.written.clear()
    deliver(orders, shop, an_order(1001, amount="0.50"), slices=DAY)
    return shop, orders


def pressed(
    client: TestClient, shown: BeautifulSoup, button: str, ticked: tuple[str, ...] = (), **typed: str
) -> Response:
    """Sends the form of the button that reads `button`, with these boxes ticked and these fields typed, as a browser does."""
    [found] = [each for each in shown.select("main button") if text_of(each) == button]
    form = found.find_parent("form")
    assert form is not None
    fields: dict[str, list[str]] = {}
    for each in form.select("input"):
        name, value = str(each["name"]), str(each.get("value", ""))
        if each.get("type") == "checkbox" and value not in ticked:
            continue
        fields.setdefault(name, []).append(typed.get(name, value))
    if "name" in found.attrs:
        fields.setdefault(str(found["name"]), []).append(str(found["value"]))
    return client.post(str(form["action"]), data=fields)


def confirmed(client: TestClient, path: str, button: str, ticked: tuple[str, ...] = ()) -> BeautifulSoup:
    """The page that says what the button's decision will do."""
    answer = pressed(client, page(client, path), button, ticked)
    assert answer.status_code == 200, answer.text
    return soup(answer.text)


# The list.


def test_the_holds_are_listed_with_why_they_wait_and_how_much_they_hold(client: TestClient, route: NewRoute):
    shop, orders = Shop(), route(OVER_TWO)
    deliver(orders, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(orders, shop, an_order(1001), slices=DAY)

    shown = page(client, "/holds")

    slice_, _, why, changes, waited, state = row(shown, "18 Oct 2026")
    assert (slice_, why, changes, state) == ("18 Oct 2026", "would delete 3 of 4 records", "3", "Waiting")
    assert waited.endswith("s")
    assert [each["href"] for each in shown.select("tbody th a")] == [path_of(orders)]
    assert words(shown, "main > p") == ["1 hold waits."]


def test_the_list_is_narrowed_and_paged(client: TestClient, route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hold_list, "PAGE", 2)
    orders = route({"approval": "every-delivery"})
    for day in ("2026-10-18", "2026-10-19", "2026-10-20"):
        deliver(orders, Shop(), an_order(1001, day=day), slices=[{"day": day}])
    first = page(client, "/holds")
    deciding.decide(orders.store, approver(orders), waiting_holds(orders)[0], approve=True, reason=None)

    [more] = first.select(".paging a")
    second = page(client, str(more["href"]))
    approved = page(client, "/holds?state=approved")

    assert words(first, "tbody th") == ["18 Oct 2026", "19 Oct 2026"]
    assert words(second, "tbody th") == ["20 Oct 2026", "18 Oct 2026"]
    assert words(second, ".paging a") == ["First holds"]
    assert words(approved, "tbody th") == ["18 Oct 2026"]
    assert "Approved by olive, " in row(approved, "18 Oct 2026")[-1]
    assert words(page(client, "/holds?route=nowhere&state=else"), "main > p") == ["2 holds wait.", "No hold matches."]


def test_a_hold_waiting_too_long_is_marked(client: TestClient, route: NewRoute, site: Site):
    orders = three_moves(route)
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.hold SET created_at = created_at - interval '2 days'")

    assert row(page(client, "/holds"), "18 Oct 2026")[-1] == "Waiting Waiting too long"
    assert "Waiting too long" in words(page(client, path_of(orders)), ".badge")


def test_a_withdrawn_hold_is_listed_and_shown(client: TestClient, route: NewRoute, site: Site):
    orders = three_moves(route)
    path = path_of(orders)
    orders.run(lambda tx: start_route(tx, orders.route_id, "restarted"))

    assert row(page(client, "/holds?state=withdrawn"), "18 Oct 2026")[-1].startswith("Withdrawn")
    shown = page(client, path)
    assert words(shown, ".opening") == ["Withdrawn: nobody decided it."]
    assert fact(shown, "Reason") == "restarted from the current state"


def test_a_route_no_longer_in_the_code_is_named_without_a_link(client: TestClient, route: NewRoute, site: Site):
    orders = three_moves(route)
    addresses = ("/holds", path_of(orders))
    links = "main a[href^='/routes/']"
    before = [len(page(client, each).select(links)) for each in addresses]
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [orders.route_id])

    assert before == [1, 1]
    assert [page(client, each).select(links) for each in addresses] == [[], []]


def test_a_hold_decided_in_parts_says_how_much_was_approved_and_rejected(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    path = path_of(orders)
    pressed(client, confirmed(client, path, "Approve ticked", ("1001", "1002")), "Send 2 changes")
    pressed(client, confirmed(client, path, "Reject all"), "Reject 1 change", reason="too dear")

    assert words(page(client, path), ".opening") == ["Decided in parts: 2 changes approved, 1 rejected."]
    _, _, _, changes, _, state = row(page(client, "/holds"), "18 Oct 2026")
    assert changes == "3"
    assert state.startswith("Decided in parts 2 changes approved, 1 rejected, the last by olive, ")


def test_a_hold_part_of_which_was_decided_says_what_was_done_and_what_went(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    path = path_of(orders)
    done = pressed(client, confirmed(client, path, "Approve ticked", ("1001",)), "Send 1 change")
    told = words(page(client, done.headers["location"]), ".notice")
    pressed(client, confirmed(client, path, "Reject ticked", ("1002",)), "Reject 1 change", reason="too dear")
    before = words(page(client, path), ".opening")
    deliver_all(orders, Shop())

    after = page(client, path)
    assert told == ["Approved 1 change of the hold: 1 update. 2 changes still wait."]
    assert "1 other of the delivery already went." in before[0]
    assert words(after, ".opening")[0].endswith(
        "2 others of the delivery already went. Of this hold, 1 change was approved and 1 was rejected before."
    )
    assert words(after, ".notice") == []


def two_groups(route: NewRoute) -> Ledger:
    """A route approved by department, its orders held in two holds of one slice: 1001 of dairy, 1002 of bakery."""
    orders = route({"approval": "by-group", "approval-group": "department", **NO_LIMITS})
    records = [{**an_order(1001), "department": "dairy"}, {**an_order(1002), "department": "bakery"}]
    deliver(orders, Shop(), *records)
    return orders


def test_two_holds_of_one_slice_are_told_apart_by_their_group(client: TestClient, route: NewRoute, site: Site):
    orders = two_groups(route)
    paths = [f"/holds/{hold_id}" for hold_id in waiting_holds(orders)]
    with signed_in(site, "ann") as ann:
        with psycopg.connect(site.url) as connection:
            connection.execute("UPDATE fcon.user SET is_hold_approver = true WHERE name = 'ann'")
        unseen = [words(page(ann, each), "h1") for each in ("/holds", *paths)]
        text = ann.get("/holds").text + "".join(ann.get(each).text for each in paths)
        listed = words(page(ann, "/holds"), "tbody th")

    assert words(page(client, "/holds"), "tbody th") == [
        "18 Oct 2026, department dairy",
        "18 Oct 2026, department bakery",
    ]
    assert [words(page(client, each), "h1") for each in paths] == [
        ["Hold of 18 Oct 2026, department dairy"],
        ["Hold of 18 Oct 2026, department bakery"],
    ]
    assert words(confirmed(client, paths[1], "Approve all"), "main > p")[0].startswith("18 Oct 2026, department bakery")
    assert listed == ["18 Oct 2026, department 1", "18 Oct 2026, department 2"]
    assert unseen[1:] == [["Hold of 18 Oct 2026, department 1"], ["Hold of 18 Oct 2026, department 2"]]
    assert "dairy" not in text and "bakery" not in text


def group_by(site: Site, orders: Ledger, field: str) -> None:
    """Has the route's flow group by the field, as a new version of it would."""
    with psycopg.connect(site.url) as connection:
        connection.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, '{settings,approval-group}',"
            " to_jsonb(%s::text)) WHERE entry_id = %s",
            [field, orders.route_id],
        )


def test_a_group_whose_value_cannot_be_told_is_numbered(
    client: TestClient, route: NewRoute, site: Site, monkeypatch: pytest.MonkeyPatch
):
    orders = two_groups(route)
    group_by(site, orders, "customer")
    regrouped = words(page(client, "/holds"), "tbody th")
    group_by(site, orders, "slice")
    by_slice = words(page(client, "/holds"), "tbody th")
    group_by(site, orders, "department")
    monkeypatch.setattr(hold_facts, "MOST_BLOCKS", 0)

    assert regrouped == ["18 Oct 2026, customer 1", "18 Oct 2026, customer 2"]
    assert by_slice == ["18 Oct 2026, group 1", "18 Oct 2026, group 2"]
    assert words(page(client, "/holds"), "tbody th") == ["18 Oct 2026, department 1", "18 Oct 2026, department 2"]


def test_what_waits_only_with_its_delivery_is_not_said_to_wait_for_every_change(client: TestClient, route: NewRoute):
    orders = route({**NO_LIMITS, "approval-rule.dear": "amount above 100, hold delivery"})
    deliver(orders, Shop(), an_order(1001, amount="500.00"), an_order(1002))

    assert words(page(client, path_of(orders)), ".groups tbody th a") == ["dear", "Waits with the rest of its delivery"]


def test_a_hold_of_a_replaced_change_says_only_what_its_last_decision_covered(
    client: TestClient, route: NewRoute, site: Site
):
    orders = three_moves(route)
    path = path_of(orders)
    pressed(client, confirmed(client, path, "Approve all"), "Send 3 changes")
    with psycopg.connect(site.url) as connection:  # as when a newer change of the record took its place
        connection.execute(
            "UPDATE fcon.waiting_record SET state = 'replaced', released_delivery_id = NULL WHERE key = '1001'"
        )

    assert words(page(client, path), ".opening") == ["Approved: 3 changes by its last decision."]


def test_a_hold_from_before_its_changes_were_kept_says_so_and_is_decided(
    client: TestClient, route: NewRoute, site: Site
):
    records, (_, whole) = three_moves(route), a_whole_delivery_that_deletes(route)
    with psycopg.connect(site.url) as connection:
        connection.execute("DELETE FROM fcon.kept_change_block")

    shown = [page(client, path_of(each)) for each in (records, whole)]

    assert [words(each, ".opening")[0].partition(" to go")[0] for each in shown] == [
        "3 changes wait",
        "The delivery waits",
    ]
    assert [words(each, ".note")[0].partition(" was not kept")[0] for each in shown] == [
        "What 3 changes would do",
        "The delivery waits as a whole: every delivery needs approval.",
    ]
    assert "What the delivery would do was not kept" in " ".join(words(shown[1], ".note"))


def test_an_address_the_database_could_not_hold_is_the_first_page_or_not_found(client: TestClient, route: NewRoute):
    path = path_of(three_moves(route))

    assert len(page(client, "/holds?route=%00&state=%00&after=%00").select("tbody tr")) == 1
    assert len(page(client, f"{path}?by=%00&only=&from=%00").select(".changes-list li")) == 3
    assert client.get("/holds/x%00").status_code == 404


def test_no_hold_says_so(client: TestClient):
    assert words(page(client, "/holds"), "main > p") == ["No hold waits.", "No hold matches."]


# A hold.


def test_a_hold_opens_with_what_waits_where_it_goes_and_what_went(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    shown = page(client, path_of(orders))
    name = orders.run(lambda tx: route_of(tx, orders.route_id)).name

    assert words(shown, ".opening") == [f"3 changes wait to go to {name}. 1 other of the delivery already went."]
    assert (fact(shown, "Slice"), fact(shown, "Changes")) == ("18 Oct 2026", "3 updates")
    assert [each["href"] for each in shown.select(".facts a")] == [
        f"/routes/{name}",
        f"/deliveries/{orders.deliveries()[-1]}",
    ]


def test_each_change_is_one_line_the_biggest_first_that_opens_to_the_three_sides(client: TestClient, route: NewRoute):
    shown = page(client, path_of(three_moves(route)))

    assert words(shown, "main h2") == ["3 changes, the biggest first"]
    assert words(shown, "details summary .says") == [
        "amount 10.00 → 30.00, +200%; order_id – → 1002; ordered_at – → 2026-10-18T09:30:00+00:00; and 1 more field",
        "amount 10.00 → 20.00, +100%; order_id – → 1003; ordered_at – → 2026-10-18T09:30:00+00:00; and 1 more field",
        "amount 10.00 → 15.00, +50%; order_id – → 1001; ordered_at – → 2026-10-18T09:30:00+00:00; and 1 more field",
    ]
    opened = shown.select("details")[0]
    assert [text_of(each) for each in opened.select("tbody tr:first-child > *")] == [
        "amount changes",
        "30.00",
        "30.00",
        "10.00",
    ]
    assert "What is there now was read from the destination." in text_of(opened)


def test_the_flows_review_titles_a_record_beside_its_key(client: TestClient, route: NewRoute):
    orders = route(PRICE_MOVES, review={"title": "name", "fields": ["amount"]})
    milk = {**an_order(1001, amount="200.00"), "name": "<b>Milk</b> 1 l"}
    deliver(orders, Shop(has={"1001#0": {**milk, "amount": "100.00"}}), milk)

    shown = page(client, path_of(orders))

    assert words(shown, "details summary strong") == ["<b>Milk</b> 1 l"]
    assert words(shown, "details summary .detail") == ["1001"]
    assert words(shown, "details summary .says") == ["amount 100.00 → 200.00, +100%"]


def test_the_groups_have_their_counts_and_buttons(client: TestClient, route: NewRoute):
    path = path_of(three_moves(route))
    by_reason, by_field = page(client, path), page(client, f"{path}?by=field")

    assert row(by_reason, "price-moves amount moves over 30%")[1] == "3"
    assert [row(by_field, name)[1] for name in ("dairy", "bakery")] == ["2", "1"]
    assert words(by_field, ".narrowing a[aria-current]") == ["By department"]
    assert "dairy" not in "".join(str(each["href"]) for each in by_field.select("a[href]"))


def test_a_page_narrowed_to_a_group_shows_its_changes_only(client: TestClient, route: NewRoute):
    path = path_of(three_moves(route))
    [_, bakery] = page(client, f"{path}?by=field").select(".groups th a")

    shown = page(client, str(bakery["href"]))

    assert words(shown, "details summary strong") == ["1003"]
    assert words(shown, ".narrowed") == ["Only bakery. Show all"]
    assert words(page(client, f"{path}?by=reason&only=-"), ".narrowed") == []


def test_by_record_each_has_its_own_buttons(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    shown = page(client, f"{path_of(orders)}?by=record")

    assert shown.select(".groups") == []
    confirm = soup(pressed(client, shown, "Reject 1002", ticked=("1001",)).text)
    assert pressed(client, confirm, "Reject 1 change", reason="mistyped").status_code == 303

    assert [key for key, _ in waiting(orders)] == ["1001", "1003"]


def test_a_mass_delete_is_said_first_with_a_sample(client: TestClient, route: NewRoute):
    shop, orders = Shop(), route(OVER_TWO)
    deliver(orders, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(orders, shop, an_order(1001), slices=DAY)

    shown = page(client, path_of(orders))

    assert words(shown, ".mass-delete strong") == ["It would delete 3 of 4 records."]
    assert words(shown, ".mass-delete li") == ["1002", "1003", "1004"]
    assert fact(shown, "Changes") == "3 deletes"


def test_a_change_waiting_again_since_its_approval_is_marked(client: TestClient, route: NewRoute):
    shop, orders = Shop(has={"1001#0": {"amount": "1.00"}}), route(PRICE_MOVES)
    deliver(orders, shop, *prices(o1001="2.00"))
    deciding.decide(orders.store, approver(orders), waiting_holds(orders)[0], approve=True, reason=None)
    shop.has = {"1001#0": {"amount": "1.50"}}
    deliver_all(orders, shop)

    shown = page(client, path_of(orders))

    assert "changed since its approval" in words(shown, "details .badge")
    assert "so it waits again" in text_of(shown.select("details")[0])


def test_a_hold_of_many_changes_is_paged_and_one_too_big_says_so(
    client: TestClient, route: NewRoute, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 2)
    path = path_of(three_moves(route))
    first = page(client, path)
    second = page(client, str(first.select(".paging a")[0]["href"]))
    monkeypatch.setattr(hold_review, "MOST_READ", 2)
    big = page(client, path)

    assert (words(first, "main h2"), words(second, "main h2")) == (
        ["2 of 3 changes, the biggest first"],
        ["1 of 3 changes, the biggest first"],
    )
    assert words(second, "details summary strong") == ["1001"]
    assert words(second, ".paging a") == ["Previous changes"]
    assert words(big, "main h2") == ["2 of 3 changes"]
    assert any("not the biggest first" in note for note in words(big, ".note"))
    last = page(client, str(big.select(".paging a")[0]["href"]))
    assert words(last, ".paging a") == ["First changes"]


# Who may, and what they may see.


def test_an_approver_who_may_not_see_personal_data_sees_no_value_anywhere(site: Site, route: NewRoute):
    orders = three_moves(route, review={"title": "department", "fields": []})
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.user SET is_personal_data_reader = false")
    with signed_in(site) as client:
        path = path_of(orders)
        texts = [client.get(each).text for each in ("/holds", path, f"{path}?by=field", f"{path}?by=record")]
        confirm = confirmed(client, f"{path}?by=field", "Approve department 1")

    assert "1001" in texts[1]
    assert "price-moves" in texts[1]
    assert "amount moves over 30%" in texts[1]
    for text in (*texts, str(confirm)):
        assert not [value for value in ("10.00", "15.00", "20.00", "30.00", "dairy", "bakery", "50%") if value in text]


@pytest.mark.parametrize("name", ["ann", "vera"], ids=["administrator-without-the-right", "viewer-with-it"])
def test_no_page_and_no_decision_is_for_one_who_is_no_approver(site: Site, route: NewRoute, name: str):
    orders = three_moves(route)
    path = path_of(orders)
    with signed_in(site) as approvers:
        shown = page(approvers, path)
        asked = {str(each["name"]): str(each.get("value", "")) for each in shown.select(".decide input")}
    with signed_in(site, name) as client:
        token = page(client, "/runs").select_one("input[name=csrf_token]")
        assert token is not None
        fields = {**asked, "csrf_token": str(token["value"]), "decision": "approve", "reason": "x"}
        answers = [client.get("/holds"), client.get(path)]
        answers += [client.post(f"{path}/{step}", data=fields) for step in ("confirm", "decide")]

    assert [answer.status_code for answer in answers] == [403] * 4
    assert len(waiting(orders)) == 3
    with psycopg.connect(site.url) as connection:
        refused = connection.execute("SELECT count(*) FROM fcon.audit WHERE action = 'refused'").fetchone()
    assert refused is not None
    assert refused[0] >= 4


def test_another_tenants_hold_and_one_no_one_has_are_not_found(client: TestClient, site: Site):
    other = replace(site.context, tenant_id="another")
    with psycopg.connect(site.url) as connection:
        connection.execute(
            'INSERT INTO fcon.tenant SELECT (jsonb_populate_record(t, \'{"tenant_id": "another"}\')).*'
            " FROM fcon.tenant t LIMIT 1"
        )
    others = new_route(site.store, other)({"approval": "every-delivery"})
    deliver(others, Shop(), an_order(1001))

    assert client.get(path_of(others)).status_code == 404
    assert client.get(f"/holds/{UUID(int=1)}").status_code == 404
    assert client.get("/holds/none").status_code == 404
    assert words(page(client, "/holds"), "main > p")[0] == "No hold waits."


# What a decision will do, and the decision.


def test_the_confirmation_changes_nothing_and_its_form_sends_the_change(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    path = path_of(orders)

    confirm = confirmed(client, path, "Approve all")

    assert words(confirm, "h1") == ["Approve 3 changes"]
    assert len(waiting(orders)) == 3
    done = pressed(client, confirm, "Send 3 changes")
    assert (done.status_code, done.headers["location"]) == (303, f"{path}?by=reason&done=approve")
    assert words(page(client, path), ".opening") == ["Approved: 3 changes."]


def test_a_price_and_deletes_are_offered_apart(client: TestClient, route: NewRoute):
    shop, orders = a_price_and_deletes(route)

    confirm = confirmed(client, path_of(orders), "Approve all")
    assert words(confirm, "h1") == ["Approve 1 change and 2 deletes"]
    assert words(confirm, ".confirm button") == ["Send 1 change", "Delete 2 records"]
    assert pressed(client, confirm, "Send 1 change").status_code == 303
    deliver_all(orders, shop)

    assert shop.got == [("upsert", "1001")]
    assert [key for key, _ in waiting(orders)] == ["1002", "1003"]


def test_deletes_need_a_reason(client: TestClient, route: NewRoute):
    _, orders = a_price_and_deletes(route)
    confirm = confirmed(client, path_of(orders), "Approve all")

    refused = pressed(client, confirm, "Delete 2 records", reason=" ")
    assert alert_of(refused) == (400, "Approving a delete, or what the mass-delete limits held, needs a reason.")
    assert pressed(client, soup(refused.text), "Delete 2 records", reason="sold out").status_code == 303

    assert [key for key, _ in waiting(orders)] == ["1001"]


def test_a_group_is_decided_on_its_own(client: TestClient, route: NewRoute):
    orders = three_moves(route)

    confirm = confirmed(client, f"{path_of(orders)}?by=field", "Approve dairy")
    assert "1 other change waits on." in words(confirm, "main > p")
    assert (fact(confirm, "Group by department"), fact(confirm, "To decide")) == ("dairy", "2 updates")
    assert fact(confirm, "The whole hold") == "3 changes on 1 page"
    pressed(client, confirm, "Send 2 changes")

    assert [key for key, _ in waiting(orders)] == ["1003"]


def test_a_rules_group_and_what_no_rule_holds_are_decided(client: TestClient, route: NewRoute):
    orders = route({"approval": "every-record", **NO_LIMITS})
    deliver(orders, Shop(), an_order(1001))

    confirm = confirmed(client, path_of(orders), "Reject Every change waits for a person")
    assert pressed(client, confirm, "Reject 1 change", reason="mistyped").status_code == 303

    assert waiting(orders) == []


def test_a_selection_is_decided(client: TestClient, route: NewRoute):
    orders = three_moves(route)

    confirm = confirmed(client, path_of(orders), "Approve ticked", ("1001", "1003"))
    assert "Records 1001, 1003." in words(confirm, "main > p")
    pressed(client, confirm, "Send 2 changes")

    assert [key for key, _ in waiting(orders)] == ["1002"]


def test_nothing_ticked_asks_to_tick(client: TestClient, route: NewRoute):
    path = path_of(three_moves(route))

    assert alert_of(pressed(client, page(client, path), "Approve ticked")) == (400, NOTHING_TICKED)


def test_a_second_press_decides_nothing_and_says_so(client: TestClient, route: NewRoute, site: Site):
    orders = three_moves(route)
    confirm = confirmed(client, path_of(orders), "Approve all")

    first, second = (pressed(client, confirm, "Send 3 changes") for _ in range(2))

    assert first.status_code == 303
    assert alert_of(second) == (409, DECIDED_ALREADY)
    assert len([each for each in site.audited("fcon.hold") if each[1] == "update"]) == 1


def test_a_page_read_before_another_decision_decides_nothing(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    path = path_of(orders)
    read = page(client, path)
    confirm = confirmed(client, path, "Approve all")
    pressed(client, confirmed(client, path, "Approve ticked", ("1001",)), "Send 1 change")

    assert alert_of(pressed(client, read, "Approve all")) == (409, CHANGED)
    assert alert_of(pressed(client, confirm, "Send 3 changes")) == (409, CHANGED)
    assert len(waiting(orders)) == 2


@pytest.mark.parametrize(
    "named",
    [{"key": "9999"}, {"rule": "no-such"}, {"group": f"department=0.{UUID(int=7)}.0"}],
    ids=["key", "rule", "group"],
)
def test_a_form_naming_what_the_hold_has_not_decides_nothing(
    client: TestClient, route: NewRoute, named: dict[str, str]
):
    orders = three_moves(route)
    path = path_of(orders)
    fields = {str(each["name"]): str(each.get("value", "")) for each in page(client, path).select(".decide input")}

    answers = [
        client.post(f"{path}/{step}", data={**fields, "decision": "approve", **named}) for step in ("confirm", "decide")
    ]

    assert [alert_of(answer) for answer in answers] == [(400, NOT_IN_IT)] * 2
    assert len(waiting(orders)) == 3


@pytest.mark.parametrize(
    "named",
    [
        {"decision": "maybe"},
        {"decision": "approve", "group": "department=dairy"},
        {"decision": "approve", "kinds": "all"},
        {"decision": "approve", "key": [str(each) for each in range(500)]},
        {"decision": "approve", "reason": "a\x00b"},
    ],
    ids=["decision", "group", "kinds", "too-many-keys", "reason"],
)
def test_a_form_no_page_makes_is_refused(client: TestClient, route: NewRoute, named: dict[str, str | list[str]]):
    orders = three_moves(route)
    path = path_of(orders)
    fields = {str(each["name"]): str(each.get("value", "")) for each in page(client, path).select(".decide input")}

    assert client.post(f"{path}/decide", data={**fields, **named}).status_code == 400
    assert len(waiting(orders)) == 3


def test_no_page_names_a_group_by_anything_its_value_can_be_guessed_from(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    places = [each.place for each in orders.run(lambda tx: waiting_of(tx, waiting_holds(orders)[0], locked=False))]
    answer = client.get(f"{path_of(orders)}?by=field")

    groups = {str(each["value"]) for each in soup(answer.text).select(".decide input[name=group]")}

    assert groups == {f"department={place.text}" for place in (places[0], places[2]) if place is not None}
    assert not [name for name in ("dairy", "bakery") if group_digest(name) in answer.text]


def test_the_digest_a_value_has_names_no_group(client: TestClient, route: NewRoute):
    orders = three_moves(route)
    path = path_of(orders)
    fields = {str(each["name"]): str(each.get("value", "")) for each in page(client, path).select(".decide input")}
    guessed = {**fields, "decision": "approve", "group": f"department={group_digest('dairy')}"}

    assert client.post(f"{path}/confirm", data=guessed).status_code == 400
    assert page(client, f"{path}?by=field&only={group_digest('dairy')}").select(".changes-list li") == []


# A delivery held as one.


def a_whole_delivery_that_deletes(route: NewRoute) -> tuple[Shop, Ledger]:
    """A delivery held as one: order 1001 changed, 1002 deleted."""
    shop, orders = Shop(), route({"approval": "every-delivery"})
    deliver(orders, shop, an_order(1001), an_order(1002))
    deciding.decide(orders.store, approver(orders), waiting_holds(orders)[0], approve=True, reason=None)
    deliver_all(orders, shop)
    deliver(orders, shop, an_order(1001, amount="12.00"), slices=DAY)
    return shop, orders


def test_a_whole_delivery_is_decided_whole_its_deletes_ticked(client: TestClient, route: NewRoute):
    _, orders = a_whole_delivery_that_deletes(route)
    path = path_of(orders)
    shown = page(client, path)
    assert shown.select("input[type=checkbox], .groups button") == []
    assert "The delivery waits as a whole: every delivery needs approval." in words(shown, ".note")
    assert "all together as one delivery. Nothing else of the delivery has gone." in words(shown, ".opening")[0]

    confirm = confirmed(client, path, "Approve delivery")
    assert words(confirm, ".tick") == ["Delete 1 record too"]
    unticked = pressed(client, confirm, "Send the delivery", reason="closed")
    assert alert_of(unticked) == (400, DELETES_NOT_TICKED)
    done = pressed(client, soup(unticked.text), "Send the delivery", ("deletes",), reason="closed")

    assert (done.status_code, waiting_holds(orders)) == (303, [])


def test_a_whole_delivery_is_rejected_with_a_reason_that_its_page_shows(client: TestClient, route: NewRoute):
    _, orders = a_whole_delivery_that_deletes(route)
    path = path_of(orders)

    confirm = confirmed(client, path, "Reject delivery")
    pressed(client, confirm, "Reject 1 change and 1 delete", reason="<i>wrong</i> day")
    shown = page(client, path)

    assert words(shown, ".opening") == ["Rejected: 2 changes."]
    assert fact(shown, "Reason") == "<i>wrong</i> day"
    assert fact(shown, "Decided").startswith("by olive, ")

    name = "UPDATE fcon.user SET display_name = 'Olive Grant' WHERE tenant_id = %(tenant_id)s AND name = 'olive'"
    orders.run(lambda tx: tx.execute(name))
    assert fact(page(client, path), "Decided").startswith("by Olive Grant, ")
    assert "by Olive Grant, " in text_of(page(client, "/holds?state=rejected"))


def test_a_delivery_that_may_delete_unseen_says_so(client: TestClient, route: NewRoute, site: Site):
    shop, orders = Shop(), route(OVER_TWO, write_mode="replace_slice")
    first = deliver(orders, shop, an_order(1001), an_order(1002))
    with psycopg.connect(site.url) as connection:  # so what the slice has is not known
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [first])
    deliver(orders, shop, an_order(1001, amount="12.00"), slices=DAY)

    confirm = confirmed(client, path_of(orders), "Approve delivery")

    assert words(confirm, ".tick") == ["Send it although how many records it would delete is not known"]


def test_a_protected_environment_needs_a_reason_to_send_anything(site: Site, route: NewRoute):
    orders = three_moves(route)
    with signed_in(site, protected=True) as client:
        confirm = confirmed(client, path_of(orders), "Approve all")
        refused = pressed(client, confirm, "Send 3 changes")
        assert alert_of(refused) == (400, "Staging needs a reason for every change.")
        assert pressed(client, soup(refused.text), "Send 3 changes", reason="checked").status_code == 303

    assert ("user", "update", "checked") in [
        (str(who).split(":")[0], *rest) for who, *rest in site.audited("fcon.hold")
    ]
