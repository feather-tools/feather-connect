"""A hold's waiting changes are shown a page at a time, paged by where each is kept (convention 14; approval-gate, decision 9)."""

import pytest
from gate_kit import PRICE_MOVES, NewRoute, Shop, approver, deliver, new_route, prices, waiting_holds
from server_kit import Ledger, an_order

from fcon_server.delivery import hold_changes, holds
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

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
