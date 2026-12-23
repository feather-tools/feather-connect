"""How many later changes wait behind a hold, as an approver is shown it (approval-gate, design decision 9)."""

import pytest
from gate_kit import (
    PRICE_MOVES,
    NewRoute,
    Shop,
    approver,
    deliver,
    new_route,
    prices,
    waiting_holds,
)
from server_kit import Ledger, an_order

from fcon_server.delivery import holds
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def shown(route: Ledger) -> tuple[int, dict[str, int]]:
    """How many later changes are behind the route's one hold, and behind each of its changes."""
    [hold_id] = waiting_holds(route)
    hold = holds.show_hold(route.store, approver(route), hold_id)
    return hold.behind, {change.key: change.behind for change in hold.changes}


def test_every_later_change_of_a_waiting_record_is_counted(route: NewRoute):
    shop, orders = Shop(has={"1001#0": {"amount": "1.00"}, "1002#0": {"amount": "1.00"}}), route(PRICE_MOVES)
    deliver(orders, shop, *prices(o1001="2.00", o1002="2.00"))
    deliver(orders, shop, *prices(o1001="3.00"))
    deliver(orders, shop, *prices(o1001="4.00", o1003="4.00"))

    assert shown(orders) == (2, {"1001": 2, "1002": 0})


def test_what_is_behind_a_group_is_counted_by_its_hold(route: NewRoute):
    shop, orders = Shop(), route({"approval": "by-group", "approval-group": "note"})
    deliver(orders, shop, {**an_order(1001), "note": "dairy"})
    deliver(orders, shop, {**an_order(1002), "note": "dairy"})

    assert shown(orders) == (1, {"1001": 0})


def test_the_later_versions_of_a_slice_are_behind_its_whole_delivery_that_waits(route: NewRoute):
    shop, orders = Shop(), route({"approval": "every-delivery"})
    deliver(orders, shop, an_order(1001), an_order(1002))
    orders.seal(*prices(o1001="3.00"))
    orders.seal(*prices(o1001="4.00", o1003="4.00"))
    orders.seal(an_order(1001, day="2026-10-19"))

    assert shown(orders) == (3, {"1001": 2, "1002": 0})


def test_only_a_later_versions_own_changes_are_behind_each_record_once(route: NewRoute):
    shop, orders = Shop(), route({"approval": "every-delivery"})
    deliver(orders, shop, *prices(o1001="2.00", o1002="2.00"))
    twice = [*prices(o1001="3.00", o1002="2.00"), *prices(o1001="4.00")]  # 1002 is as it was
    orders.seal(*twice, block_size=1)

    assert shown(orders) == (1, {"1001": 1, "1002": 0})
