"""The holds a page at a time, those waiting first, each with why it waits and how much it holds (dashboard-pages, approvals)."""

import re
from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from gate_kit import (
    DAY,
    NO_LIMITS,
    OVER_TWO,
    PRICE_MOVES,
    NewRoute,
    Shop,
    approve,
    approver,
    deliver,
    new_route,
    prices,
    waiting_holds,
)
from server_kit import Ledger, an_order

from fcon_server.dashboard import hold_list
from fcon_server.dashboard.hold_list import HoldLine, HoldsFilter, HoldsPage, hold_key
from fcon_server.delivery import deciding
from fcon_server.delivery.parts import Part
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, GrantMissingError, Role

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class Check:
    """A table's check, as the database writes it."""

    text: str


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def listed(route: Ledger, narrowed: HoldsFilter | None = None, after: str | None = None) -> HoldsPage:
    return hold_list.holds_page(route.store, approver(route), narrowed or HoldsFilter(), hold_key(after))


def one(route: Ledger) -> HoldLine:
    [line] = listed(route).holds
    return line


def three_whole_holds(orders: Ledger) -> list[UUID]:
    """A delivery of each of three days held as one; the holds, oldest first."""
    for day in ("2026-10-18", "2026-10-19", "2026-10-20"):
        deliver(orders, Shop(), an_order(1001, day=day), slices=[{"day": day}])
    return waiting_holds(orders)


def test_a_mass_delete_is_listed_with_how_many_it_would_delete(route: NewRoute):
    shop, orders = Shop(), route(OVER_TWO)
    deliver(orders, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(orders, shop, an_order(1001), slices=DAY)

    line = one(orders)

    assert (line.why, line.changes) == (("would delete 3 of 4 records",), 3)
    assert (line.hold.slice, line.hold.state) == ("18 Oct 2026", "waiting")
    assert line.decided_at is None


def test_every_state_a_hold_can_be_in_is_listed(store: Store, tenant: Context):
    query = """SELECT pg_get_constraintdef(oid) AS text FROM pg_constraint
        WHERE conname = 'hold_state' AND %(tenant_id)s <> ''"""
    with store.transaction(tenant) as tx:
        check = tx.fetch_one(Check, query)

    assert check is not None
    assert set(re.findall(r"'([a-z_]+)'", check.text)) == set(hold_list.STATES)


def test_a_hold_of_records_is_listed_with_the_rules_that_still_hold_it(route: NewRoute):
    orders = route({"approval-rule.low": "amount below 1.00", "approval-rule.high": "amount above 100.00", **NO_LIMITS})
    deliver(orders, Shop(), *prices(o1001="0.50", o1002="200.00", o1003="300.00"))
    [hold_id] = waiting_holds(orders)

    before = one(orders)
    deciding.decide(orders.store, approver(orders), hold_id, Part(rule="low"), approve=True, reason=None)
    after = one(orders)
    approve(orders)
    decided = one(orders)

    assert (before.why, before.changes) == (("high", "low"), 3)
    assert (after.why, after.changes) == (("high",), 2)
    assert (decided.why, decided.changes, decided.hold.state) == (("high", "low"), 3, "approved")
    assert decided.decided_at is not None


def test_changes_no_rule_holds_and_a_delivery_held_whole_say_why(route: NewRoute):
    each, whole = route({"approval": "every-record", **NO_LIMITS}), route({"approval": "every-delivery"})
    deliver(each, Shop(), an_order(1001))
    deliver(whole, Shop(), an_order(1001), an_order(1002))

    assert {(line.why, line.changes) for line in listed(whole).holds} == {
        (("every change waits for a person",), 1),
        (("every delivery needs approval",), 2),
    }


def test_the_waiting_holds_come_first_the_oldest_on_top_then_the_decided_newest_first(
    route: NewRoute, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(hold_list, "PAGE", 2)
    orders = route({"approval": "every-delivery"})
    first, second, third = three_whole_holds(orders)
    for each in (first, second):
        deciding.decide(orders.store, approver(orders), each, approve=True, reason=None)

    page = listed(orders)
    assert page.next is not None
    rest = listed(orders, after=page.next.text)

    assert [line.hold.id for line in page.holds] == [third, second]
    assert ([line.hold.id for line in rest.holds], rest.next) == ([first], None)
    assert page.waiting == rest.waiting == 1


def test_the_waiting_holds_are_paged_by_key(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(hold_list, "PAGE", 2)
    orders = route({"approval": "every-delivery"})
    first, second, third = three_whole_holds(orders)

    page = listed(orders)
    assert page.next is not None

    assert [line.hold.id for line in page.holds] == [first, second]
    assert [line.hold.id for line in listed(orders, after=page.next.text).holds] == [third]


def test_the_list_is_narrowed_to_a_state_and_a_route(route: NewRoute):
    orders, others = route({"approval": "every-delivery"}), route({"approval": "every-delivery"})
    first, second, third = three_whole_holds(orders)
    deciding.decide(orders.store, approver(orders), first, approve=False, reason="not now")
    deciding.decide(orders.store, approver(orders), second, approve=True, reason=None)
    names = listed(others).routes

    def ids(narrowed: HoldsFilter) -> list[UUID]:
        return [line.hold.id for line in listed(orders, narrowed).holds]

    assert ids(HoldsFilter(state="waiting")) == [third]
    assert ids(HoldsFilter(state="rejected")) == [first]
    assert ids(HoldsFilter(route=names[0])) == [third, second, first]
    assert ids(HoldsFilter(route="shop-flows.nowhere")) == []


@pytest.mark.parametrize("text", [None, "", "waiting", "sometime~2026-10-18", "waiting~x~y"])
def test_a_key_that_does_not_read_back_is_none(text: str | None):
    assert hold_key(text) is None


def test_the_values_a_change_matched_by_are_on_no_line(route: NewRoute):
    orders = route(PRICE_MOVES)
    deliver(orders, Shop(has={"1001#0": {"amount": "1.00"}}), *prices(o1001="2.00"))

    assert one(orders).why == ("price-moves",)


def test_the_list_is_an_approvers(route: NewRoute):
    orders = route({})
    operator = Caller(replace(orders.tenant), Role.ADMINISTRATOR)

    with pytest.raises(GrantMissingError):
        hold_list.holds_page(orders.store, operator, HoldsFilter())
