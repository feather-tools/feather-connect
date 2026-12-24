"""A hold's waiting changes are shown a page at a time, paged by where each is kept (convention 14; approval-gate, decision 9)."""

from collections.abc import Collection
from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from gate_kit import DAY, OVER_TWO, PRICE_MOVES, NewRoute, Shop, approver, deliver, new_route, prices, waiting_holds
from server_kit import Ledger, an_order

from fcon_server.delivery import deciding, hold_changes, hold_groups, holds, kept, parts
from fcon_server.delivery.hold_changes import Totals
from fcon_server.delivery.hold_groups import By, ChangeGroup
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.parts import NO_RULE, Group
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

FIVE = ("1001", "1002", "1003", "1004", "1005")


@pytest.fixture
def route(store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch) -> NewRoute:
    monkeypatch.setattr(hold_changes, "HOLD_PAGE", 2)
    return new_route(store, tenant)


def pages(route: Ledger, start: str | None = None) -> list[list[str]]:
    """The keys of each page of the route's one hold, read from `start` to the last page."""
    [hold_id] = waiting_holds(route)
    found: list[list[str]] = []
    while True:
        hold = holds.show_hold(route.store, approver(route), hold_id, start)
        found.append([change.key for change in hold.changes])
        if hold.next is None:
            return found
        start = hold.next


def five_held(route: NewRoute) -> Ledger:
    """A route whose rule held five price moves, kept two to a block."""
    was = {f"{key}#0": {"amount": "1.00"} for key in FIVE}
    orders = route(PRICE_MOVES)
    deliver(orders, Shop(has=was), *prices(**{f"o{key}": "2.00" for key in FIVE}), block_size=2)
    return orders


def test_a_records_holds_changes_come_a_page_at_a_time_in_the_order_they_would_go(route: NewRoute):
    assert pages(five_held(route)) == [["1001", "1002"], ["1003", "1004"], ["1005"]]


def test_a_whole_deliverys_changes_come_a_page_at_a_time(route: NewRoute):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), *(an_order(int(key)) for key in FIVE), block_size=2)

    assert pages(orders) == [["1001", "1002"], ["1003", "1004"], ["1005"]]


def test_a_page_whose_start_does_not_read_back_is_the_first(route: NewRoute):
    orders = five_held(route)

    assert pages(orders, "not a place")[0] == ["1001", "1002"]


def test_a_full_last_page_says_nothing_follows(route: NewRoute):
    orders = route(PRICE_MOVES)
    was = {"1001#0": {"amount": "1.00"}, "1002#0": {"amount": "1.00"}}
    deliver(orders, Shop(has=was), *prices(o1001="2.00", o1002="2.00"))

    assert pages(orders) == [["1001", "1002"]]


# How much a hold holds, on every page and in its decision (decision 9; the owner, 24-Dec-2026).


def test_every_page_of_a_records_hold_gives_its_totals(route: NewRoute):
    orders = five_held(route)
    [hold_id] = waiting_holds(orders)
    first = holds.show_hold(orders.store, approver(orders), hold_id)
    last = holds.show_hold(orders.store, approver(orders), hold_id, "2.ffffffff-ffff-ffff-ffff-ffffffffffff.0")

    assert first.totals == last.totals == Totals(changes=5, new=0, updates=5, deletes=0, pages=3)


def test_a_whole_deliverys_new_records_are_counted_as_new(route: NewRoute):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), *(an_order(int(key)) for key in FIVE), block_size=2)
    [hold_id] = waiting_holds(orders)

    assert holds.show_hold(orders.store, approver(orders), hold_id).totals == Totals(5, 5, 0, 0, 3)


def test_deletes_a_hold_holds_are_counted_as_deletes(route: NewRoute):
    shop, orders = Shop(), route(OVER_TWO)
    deliver(orders, shop, *(an_order(int(key)) for key in FIVE[:4]))
    deliver(orders, shop, *prices(o1001="20.00"), slices=DAY)
    [hold_id] = waiting_holds(orders)

    assert holds.show_hold(orders.store, approver(orders), hold_id).totals == Totals(3, 0, 0, 3, 2)


def test_a_decision_says_how_much_it_decided_and_keeps_it_with_the_hold(route: NewRoute):
    orders = five_held(route)
    [hold_id] = waiting_holds(orders)

    decided = deciding.decide(orders.store, approver(orders), hold_id, approve=True, reason=None)

    assert decided.totals == Totals(changes=5, new=0, updates=5, deletes=0)
    assert decided_totals(orders, hold_id) == {"changes": 5, "new": 0, "updates": 5, "deletes": 0}


@dataclass(frozen=True)
class Kept:
    decided_totals: object


def decided_totals(route: Ledger, hold_id: UUID) -> object:
    query = "SELECT decided_totals FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    found = route.run(lambda tx: tx.fetch_one(Kept, query, {"id": hold_id}))
    return None if found is None else found.decided_totals


def nothing_kept(_tx: Transaction, _block_ids: Collection[UUID]) -> dict[UUID, list[KeptChange]]:
    """Reads blocks that were all dropped after the page found them: none is there any more."""
    return {}


def test_a_page_leaves_out_what_a_decision_dropped_while_it_was_read(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    orders = five_held(route)
    [hold_id] = waiting_holds(orders)
    monkeypatch.setattr(kept, "read", nothing_kept)  # every block decided and dropped meanwhile

    assert holds.show_hold(orders.store, approver(orders), hold_id).changes == []


def test_a_whole_deliverys_page_leaves_out_what_a_rejection_dropped_while_it_was_read(
    route: NewRoute, monkeypatch: pytest.MonkeyPatch
):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), *(an_order(int(key)) for key in FIVE), block_size=2)
    [hold_id] = waiting_holds(orders)
    monkeypatch.setattr(kept, "read", nothing_kept)  # every block rejected and dropped meanwhile

    assert holds.show_hold(orders.store, approver(orders), hold_id).changes == []


@pytest.mark.parametrize("text", [None, "", "x.y.z", "1.not-a-block.2", "99999999999999999999.0.0"])
def test_a_place_that_does_not_read_back_is_the_first(text: str | None):
    assert hold_changes.place_of(text) == hold_changes.place_of(None)


def test_a_place_reads_back_as_it_was_written():
    place = hold_changes.Place(3, UUID("01a2a746-7f07-7343-af9d-1a79577197b5"), 7)

    assert hold_changes.place_of(place.text) == place


# The groups a command asks for.


def groups(route: Ledger, by: By) -> list[ChangeGroup] | None:
    [hold_id] = waiting_holds(route)
    return holds.show_hold(route.store, approver(route), hold_id, by=by).groups


def test_a_hold_is_shown_in_groups_only_when_asked(route: NewRoute):
    orders = five_held(route)
    [hold_id] = waiting_holds(orders)

    assert holds.show_hold(orders.store, approver(orders), hold_id).groups is None
    assert groups(orders, "reason") == [ChangeGroup("price-moves", None, "amount moves over 30%", 5, 0)]


def test_a_value_is_given_with_its_group_only_to_one_who_may_see_it(route: NewRoute):
    orders = route({"approval": "every-record", "approval-group": "department"})
    deliver(orders, Shop(), {**an_order(1001), "department": "dairy"})
    [hold_id] = waiting_holds(orders)
    seeing = replace(approver(orders), may_see_personal_data=True)
    [kept_at] = orders.run(lambda tx: parts.waiting_of(tx, hold_id, locked=False))
    assert kept_at.place is not None
    group = Group("department", kept_at.place).text

    assert groups(orders, "field") == [ChangeGroup(None, group, None, 1, 0)]
    assert groups(orders, "reason") == [ChangeGroup(NO_RULE, None, None, 1, 0)]
    assert holds.show_hold(orders.store, seeing, hold_id, by="field").groups == [
        ChangeGroup(None, group, "dairy", 1, 0)
    ]


def test_a_hold_too_big_to_read_is_grouped_by_reason_alone(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hold_groups, "MOST_READ", 2)
    orders = five_held(route)
    whole = route({"approval": "every-delivery"})
    deliver(whole, Shop(), *(an_order(int(key)) for key in FIVE))

    assert groups(orders, "reason") == [ChangeGroup("price-moves", None, None, 5, 0)]
    assert groups(orders, "field") is None
    assert groups(whole, "reason") is None
