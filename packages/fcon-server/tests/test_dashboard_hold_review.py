"""A hold's page as its service reads it: groups, the biggest change first, three sides of each, values only with the right (approvals)."""

from dataclasses import replace
from uuid import UUID

import psycopg
import pytest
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
    waiting_holds,
)
from server_kit import Ledger, an_order

from fcon_sdk.changes import Change
from fcon_server.change_views import change_line
from fcon_server.dashboard import hold_review
from fcon_server.dashboard.hold_review import Asked, HoldReview
from fcon_server.delivery import deciding, hold_changes, sources
from fcon_server.delivery.deciding import NoSuchHoldError
from fcon_server.delivery.hold_changes import Totals
from fcon_server.delivery.hold_groups import ChangeGroup
from fcon_server.delivery.parts import Part, group_field
from fcon_server.delivery.seen import Missing
from fcon_server.delivery.sources import review_of
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import GrantMissingError

pytestmark = pytest.mark.database

BY_DEPARTMENT = {**PRICE_MOVES, **NO_LIMITS, "approval-group": "department"}


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def reviewed(orders: Ledger, asked: Asked | None = None, *, may_see: bool = True) -> HoldReview:
    """The page of the route's one hold."""
    [hold_id] = waiting_holds(orders)
    caller = replace(approver(orders), may_see_personal_data=may_see)
    return hold_review.review_hold(orders.store, caller, hold_id, asked or Asked())


def keys(page: HoldReview) -> list[str]:
    return [change.key for change in page.changes]


def was(**amounts: str) -> Shop:
    """A shop that has these orders at these amounts."""
    return Shop(has={f"{key.removeprefix('o')}#0": {"amount": amount} for key, amount in amounts.items()})


def three_moves(route: NewRoute, **items: object) -> Ledger:
    """A hold of orders 1001, 1002 and 1003, moved by 50%, 200% and 100%, the first two of the dairy department."""
    orders = route(BY_DEPARTMENT, **items)
    records = [
        {**an_order(1001, amount="15.00"), "department": "dairy"},
        {**an_order(1002, amount="30.00"), "department": "dairy"},
        {**an_order(1003, amount="20.00"), "department": "bakery"},
        {**an_order(1004), "department": "bakery"},
    ]
    deliver(orders, was(o1001="10.00", o1002="10.00", o1003="10.00", o1004="10.00"), *records)
    return orders


def test_a_page_says_what_waits_and_how_much_of_the_delivery_went(route: NewRoute):
    orders = three_moves(route)
    page = reviewed(orders)

    assert (page.totals, page.went, page.shown) == (Totals(3, 0, 3, 0, 1), 1, 3)
    assert (page.hold.state, page.delivery_id, page.decided_at) == ("waiting", orders.deliveries()[-1], None)


def test_the_biggest_change_comes_first(route: NewRoute):
    page = reviewed(three_moves(route))

    assert (keys(page), page.order) == (["1002", "1003", "1001"], "biggest first")


def test_the_biggest_is_by_the_field_the_flow_names_which_titles_the_record_too(route: NewRoute):
    orders = route(BY_DEPARTMENT, review={"title": "name", "fields": ["weight"]})
    shop = Shop(has={each: {"amount": "10.00", "weight": 1} for each in ("1001#0", "1002#0")})
    milk = {**an_order(1001, amount="90.00"), "name": "Milk 1 l", "weight": 1}
    bread = {**an_order(1002, amount="20.00"), "name": "Bread", "weight": 2}
    deliver(orders, shop, milk, bread)

    page = reviewed(orders)

    assert [change.title for change in page.changes] == ["Bread", "Milk 1 l"]
    assert page.changes[0].fields[0].name == "weight"


def test_the_changes_are_grouped_by_reason(route: NewRoute):
    page = reviewed(three_moves(route))

    assert page.groups == (ChangeGroup("price-moves", None, "amount moves over 30%", 3, 0),)
    assert page.grouped_by == "department"


def test_the_changes_are_grouped_by_the_routes_field_and_narrowed_to_one(route: NewRoute):
    orders = three_moves(route)
    [group, _] = reviewed(orders, Asked(by="field")).groups
    page = reviewed(orders, Asked(by="field", only=(group.group or "").removeprefix("department=")))

    assert [(group.says, group.changes) for group in page.groups] == [("dairy", 2), ("bakery", 1)]
    assert (keys(page), page.shown) == (["1002", "1001"], 2)


def test_a_page_by_record_has_no_groups(route: NewRoute):
    page = reviewed(three_moves(route), Asked(by="record", only="anything"))

    assert (page.groups, page.shown) == ((), 3)


def test_a_route_that_groups_by_slice_is_grouped_by_reason(route: NewRoute):
    orders = route(PRICE_MOVES)
    deliver(orders, was(o1001="1.00"), *prices(o1001="2.00"))

    page = reviewed(orders, Asked(by="field"))

    assert (page.asked, page.grouped_by, page.groups[0].rule) == (Asked(), None, "price-moves")


def test_more_groups_than_a_page_takes_are_counted(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hold_review, "MOST_GROUPS", 1)
    page = reviewed(three_moves(route), Asked(by="field"))

    assert (len(page.groups), page.more_groups) == (1, 1)


# The three sides of a change.


def test_a_change_is_shown_beside_its_sources_record(route: NewRoute):
    def in_cents(change: Change) -> list[Change]:  # what is sent is not what the source has
        return [replace(change, record={"amount": f"{(change.record or {})['amount']}0"})]

    shop, orders = was(o1001="1.00"), route(PRICE_MOVES)
    shop.shape_of = in_cents
    deliver(orders, shop, *prices(o1001="2.00"))

    [change] = reviewed(orders).changes
    amount = change.fields[0]

    assert (amount.name, amount.source, amount.sent, amount.now) == ("amount", "2.00", "2.000", "1.00")
    assert (change.source_is, change.known_from) == (None, "destination")


def test_a_deleted_record_has_none_at_the_source(route: NewRoute):
    shop, orders = Shop(), route({**NO_LIMITS, "approval-rule.gone": "any delete"})
    deliver(orders, shop, an_order(1001), an_order(1002))
    deliver(orders, shop, an_order(1001), slices=DAY)

    [change] = reviewed(orders).changes

    assert (change.key, change.kind, change.source_is) == ("1002", "delete", Missing.NOT_THERE)
    assert change.known_from == "last sent"


def test_a_slice_replaced_shows_what_its_state_had_and_what_it_leaves_out(route: NewRoute):
    shop, orders = Shop(), route(OVER_TWO, write_mode="replace_slice")
    deliver(orders, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(orders, shop, an_order(1001), slices=DAY)

    page = reviewed(orders)

    assert {change.key: change.source_is for change in page.changes} == {
        "1001": None,
        **dict.fromkeys(("1002", "1003", "1004"), Missing.NOT_THERE),
    }
    assert (page.mass_delete, page.whole_why) == ("would delete 3 of 4 records", "would delete 3 of 4 records")
    assert [change.key for change in page.gone] == ["1002", "1003", "1004"]


def test_a_change_beside_a_slice_that_can_no_longer_be_read_is_still_shown(route: NewRoute, database_url: str):
    orders = route({"approval": "every-delivery"}, write_mode="replace_slice")
    deliver(orders, Shop(), an_order(1001))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.record_block b SET data = 'spoiled' FROM fcon.version v"
            " WHERE v.id = b.version_id AND v.dataset_id = %s",
            [orders.dataset_id],
        )

    [change] = reviewed(orders).changes

    assert (change.key, change.source_is) == ("1001", Missing.NOT_KNOWN)


def test_a_record_no_longer_kept_is_said_to_be_so(route: NewRoute, database_url: str):
    orders = route(PRICE_MOVES)
    deliver(orders, was(o1001="1.00"), *prices(o1001="2.00"))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "DELETE FROM fcon.record_block b USING fcon.version v WHERE v.id = b.version_id AND v.dataset_id = %s",
            [orders.dataset_id],
        )

    [change] = reviewed(orders).changes

    assert change.source_is == Missing.NOT_KNOWN


def test_a_record_whose_block_cannot_be_read_is_said_to_be_so(route: NewRoute, database_url: str):
    orders = route(PRICE_MOVES)
    deliver(orders, was(o1001="1.00"), *prices(o1001="2.00"))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.record_block b SET data = 'spoiled' FROM fcon.version v"
            " WHERE v.id = b.version_id AND v.dataset_id = %s",
            [orders.dataset_id],
        )

    [found] = reviewed(orders).changes

    assert (found.key, found.source_is) == ("1001", Missing.NOT_KNOWN)


def test_a_record_of_a_slices_state_is_never_taken_from_another_records_row(route: NewRoute):
    shop, orders = Shop(), route({"approval": "every-delivery", "batch-size": "1"}, write_mode="replace_slice")
    deliver(orders, shop, an_order(1001), an_order(1002))
    [first] = waiting_holds(orders)
    deciding.decide(orders.store, approver(orders), first, approve=True, reason=None)
    deliver_all(orders, shop)
    deliver(orders, shop, an_order(1001, amount="12.00"), an_order(1002), slices=DAY)

    sources = {
        change.key: next(field.source for field in change.fields if field.name == "amount")
        for change in reviewed(orders).changes
    }

    assert sources == {"1001": "12.00", "1002": "10.00"}


def test_a_hold_of_a_route_no_longer_in_the_code_has_no_field_to_group_by(route: NewRoute, database_url: str):
    orders = three_moves(route)
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [orders.route_id])

    page = reviewed(orders, Asked(by="field"))

    assert (page.grouped_by, page.groups[0].rule) == (None, "price-moves")
    assert orders.run(lambda tx: (group_field(tx, None), review_of(tx, None))) == (None, None)


# Without the right to see personal data.


def test_an_approver_who_may_not_see_personal_data_sees_no_value(route: NewRoute):
    orders = three_moves(route, review={"title": "department", "fields": []})

    page = reviewed(orders, Asked(by="field"), may_see=False)

    assert (keys(page), page.order, page.sees_values) == (["1001", "1002", "1003"], "as kept", False)
    assert [(group.says, group.changes) for group in page.groups] == [(None, 2), (None, 1)]
    assert all((change.is_hidden, change.title, change.fields) == (True, None, ()) for change in page.changes)
    assert {change.why for change in page.changes} == {"amount moves over 30%"}


# Paging, and holds too big to read whole.


def test_a_hold_is_shown_a_page_at_a_time_in_its_order(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 2)
    orders = three_moves(route)

    first, second = reviewed(orders), reviewed(orders, Asked(start="2"))
    beyond = reviewed(orders, Asked(start="99"))

    assert (keys(first), first.previous, first.next) == (["1002", "1003"], None, "2")
    assert (keys(second), second.previous, second.next) == (["1001"], "0", None)
    assert keys(beyond) == keys(first)


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page reads at most two changes to sort them."""
    monkeypatch.setattr(hold_review, "MOST_READ", 2)
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 2)


@pytest.mark.usefixtures("small")
def test_a_hold_too_big_to_sort_is_shown_as_it_is_kept_and_says_so(route: NewRoute):
    orders = three_moves(route)

    first = reviewed(orders)
    assert first.next is not None
    second = reviewed(orders, Asked(start=first.next))

    assert (keys(first), first.order, first.shown, first.previous) == (["1001", "1002"], "too many", 3, None)
    assert (keys(second), second.previous, second.next) == (["1003"], "", None)
    assert first.groups == (ChangeGroup("price-moves", None, None, 3, 0),)
    assert reviewed(orders, Asked(by="field")).groups == ()


@pytest.mark.usefixtures("small")
def test_a_whole_delivery_too_big_to_sort_has_no_groups(route: NewRoute):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), *(an_order(each) for each in (1001, 1002, 1003)))

    page = reviewed(orders)

    assert (keys(page), page.groups, page.whole_why) == (["1001", "1002"], (), "every delivery needs approval")


# Holds decided, and who may look.


def test_a_decided_hold_says_what_was_decided_and_shows_no_change(route: NewRoute):
    orders = three_moves(route)
    [hold_id] = waiting_holds(orders)
    who = approver(orders)
    deciding.decide(orders.store, who, hold_id, Part(keys=frozenset({"1001"})), approve=False, reason="mistyped")
    deciding.decide(orders.store, who, hold_id, approve=True, reason=None)

    page = hold_review.review_hold(orders.store, who, hold_id, Asked())

    assert (page.hold.state, page.changes, page.totals) == ("approved", (), Totals(2, 0, 2, 0))
    assert page.decided_at is not None


def test_a_hold_is_shown_to_an_approver_only_and_no_other_tenants(route: NewRoute):
    orders = three_moves(route)
    [hold_id] = waiting_holds(orders)
    who = approver(orders)

    with pytest.raises(NoSuchHoldError):
        hold_review.review_hold(orders.store, who, UUID(int=1), Asked())
    with pytest.raises(GrantMissingError):
        hold_review.review_hold(orders.store, replace(who, may_decide_holds=False), hold_id, Asked())


def test_a_slices_state_of_too_many_blocks_is_not_read_for_the_source(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    orders = route({"approval": "every-delivery"}, write_mode="replace_slice")
    deliver(orders, Shop(), an_order(1001))

    def read(*_: object) -> None:
        raise AssertionError("the slice was read")

    [before] = reviewed(orders).changes
    monkeypatch.setattr(sources, "MOST_BLOCKS", 0)
    monkeypatch.setattr(sources, "slice_records_as_of", read)
    [change] = reviewed(orders).changes

    assert (before.source_is, change.source_is) == (None, Missing.TOO_MUCH)
    assert (change_line(change).source_note or "").startswith("The source's record isn't shown")
