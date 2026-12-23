"""Deciding a hold, or part of it (approval-gate, design decision 9).

A hold of records is decided whole, by rule or by key, and waits until each change is decided; a
delivery held as one is decided whole. Orders are delivered through `gate_kit`'s host, `Shop`.
"""

import threading
from dataclasses import dataclass, replace
from uuid import UUID

import psycopg
import pytest
from gate_kit import (
    DAY,
    NO_LIMITS,
    OVER_TWO,
    NewRoute,
    Shop,
    approve,
    approver,
    deliver,
    deliver_all,
    judged,
    kept_changes,
    new_route,
    prices,
    reject,
    waiting,
    waiting_holds,
)
from server_kit import Ledger, an_order

from fcon_sdk.changes import Change
from fcon_sdk.core.keys import change_id
from fcon_server.delivery import deciding, sending
from fcon_server.delivery.deciding import (
    Decided,
    DecisionNeedsReasonError,
    HoldDecidedError,
    NotDecidedInPartError,
    NothingOfItWaitsError,
    Part,
)
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

RULES = {
    "approval-rule.low": "amount below 1.00",
    "approval-rule.high": "amount above 100.00",
    "approval-rule.gone": "any delete",
    **NO_LIMITS,
}


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def low_and_high(route: NewRoute) -> tuple[Shop, Ledger, UUID]:
    """A hold of order 1001, too low, and 1002 and 1003, too high."""
    shop, orders = Shop(), route(RULES)
    deliver(orders, shop, *prices(o1001="0.50", o1002="200.00", o1003="300.00"))
    [hold_id] = waiting_holds(orders)
    return shop, orders, hold_id


def decide(  # what a decision says
    route: Ledger,
    hold_id: UUID,
    part: Part | None = None,
    *,
    approve: bool = True,
    reason: str | None = "fine",
    row_version: int | None = None,
) -> Decided:
    who = approver(route)
    return deciding.decide(
        route.store, who, hold_id, part or Part(), approve=approve, reason=reason, row_version=row_version
    )


@dataclass(frozen=True)
class Row:
    state: str
    row_version: int


def hold(route: Ledger, hold_id: UUID) -> Row:
    query = "SELECT state, row_version FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    found = route.run(lambda tx: tx.fetch_one(Row, query, {"id": hold_id}))
    assert found is not None
    return found


@dataclass(frozen=True)
class Key:
    key: str


def set_aside(route: Ledger) -> list[str]:
    query = """SELECT key FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s AND state = 'open' ORDER BY key"""
    return [row.key for row in route.run(lambda tx: tx.fetch_all(Key, query, {"id": route.route_id}))]


# Part of a hold.


def test_the_changes_of_one_rule_are_approved_and_the_others_wait_on(route: NewRoute):
    shop, orders, hold_id = low_and_high(route)

    decided = decide(orders, hold_id, Part(rule="high"))
    deliver_all(orders, shop)

    assert (decided.state, decided.left) == ("waiting", 1)
    assert shop.got == [("upsert", "1002"), ("upsert", "1003")]
    assert (waiting(orders), hold(orders, hold_id).state) == ([("1001", "low")], "waiting")


def test_named_records_are_approved_and_the_others_wait_on(route: NewRoute):
    shop, orders, hold_id = low_and_high(route)

    decide(orders, hold_id, Part(keys=frozenset({"1001", "1003"})))
    deliver_all(orders, shop)

    assert (shop.got, waiting(orders)) == ([("upsert", "1001"), ("upsert", "1003")], [("1002", "high")])


def test_named_records_of_one_rule_are_those_that_are_both(route: NewRoute):
    _, orders, hold_id = low_and_high(route)

    decided = decide(orders, hold_id, Part(rule="high", keys=frozenset({"1003"})))

    assert (decided.left, [key for key, _ in waiting(orders)]) == (2, ["1001", "1002"])


def test_part_of_a_hold_is_rejected_and_the_rest_approved(route: NewRoute):
    shop, orders, hold_id = low_and_high(route)

    decide(orders, hold_id, Part(rule="low"), approve=False)
    rest = decide(orders, hold_id)
    deliver_all(orders, shop)

    assert (rest.state, rest.left, hold(orders, hold_id).state) == ("approved", 0, "approved")
    assert (set_aside(orders), [key for _, key in shop.got]) == (["1001"], ["1002", "1003"])


def test_a_hold_is_closed_once_its_last_part_is_decided(route: NewRoute):
    _, orders, hold_id = low_and_high(route)

    decide(orders, hold_id, Part(rule="high"))
    decided = decide(orders, hold_id, Part(rule="low"), approve=False)

    assert (decided.state, hold(orders, hold_id).state) == ("rejected", "rejected")


@pytest.mark.parametrize(
    "part",
    [Part(rule="moves"), Part(keys=frozenset({"1001", "1009"})), Part(rule="low", keys=frozenset({"1002"}))],
    ids=["no-such-rule", "one-key-of-none", "a-key-of-another-rule"],
)
def test_a_part_with_nothing_waiting_is_refused_and_decides_nothing(route: NewRoute, part: Part):
    _, orders, hold_id = low_and_high(route)

    with pytest.raises(NothingOfItWaitsError):
        decide(orders, hold_id, part)

    assert len(waiting(orders)) == 3


def test_a_whole_delivery_is_decided_whole(route: NewRoute):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), an_order(1001))
    [hold_id] = waiting_holds(orders)

    with pytest.raises(NotDecidedInPartError):
        decide(orders, hold_id, Part(keys=frozenset({"1001"})))

    assert hold(orders, hold_id).state == "waiting"


def test_a_piece_of_a_record_waits_on_when_another_piece_of_it_went(route: NewRoute):
    def lines(change: Change) -> list[Change]:
        if (change.record or {})["amount"] != "7.00":
            return [change]
        return [
            replace(change, change_id=change_id(change.key, n), record={"amount": amount})
            for n, amount in enumerate(("0.50", "200.00"))
        ]

    shop, orders = Shop(shape_of=lines), route(RULES)
    deliver(orders, shop, *prices(o1001="0.10", o1002="0.10"))
    deliver(orders, shop, *prices(o1001="7.00"))  # behind the first, then released with the next one
    deliver(orders, shop, *prices(o1002="200.00"))
    reject(orders)
    deliver_all(orders, shop)
    assert waiting(orders) == [("1001", "low"), ("1001", "high"), ("1002", "high")]
    [hold_id] = waiting_holds(orders)

    decide(orders, hold_id, Part(rule="high"))
    deliver_all(orders, shop)

    assert waiting(orders) == [("1001", "low")]


# Two approvers.


def test_a_hold_changed_since_it_was_looked_at_is_not_decided(route: NewRoute):
    _, orders, hold_id = low_and_high(route)
    seen = hold(orders, hold_id).row_version
    decide(orders, hold_id, Part(rule="high"), row_version=seen)

    with pytest.raises(ChangedBySomeoneElseError):
        decide(orders, hold_id, row_version=seen)

    assert waiting(orders) == [("1001", "low")]


def test_a_change_held_since_an_approver_looked_is_not_approved_unseen(route: NewRoute):
    shop, orders = Shop(), route({**RULES, "batch-size": "1"})
    attempt = orders.started(orders.seal(*prices(o1001="0.50", o1002="0.60")))
    answer = judged(orders, shop, attempt)
    answer.send(sending.BlockToSend(0, maybe_sent=False))
    [hold_id] = waiting_holds(orders)
    seen = hold(orders, hold_id).row_version
    answer.send(sending.BlockToSend(1, maybe_sent=False))

    with pytest.raises(ChangedBySomeoneElseError):
        decide(orders, hold_id, row_version=seen)

    assert len(waiting(orders)) == 2


def test_of_two_approvers_at_once_one_decides_and_the_other_is_told(route: NewRoute):
    _, orders, hold_id = low_and_high(route)
    seen = hold(orders, hold_id).row_version
    together = threading.Barrier(2)
    said: list[str] = []

    def one() -> None:
        together.wait()
        try:
            said.append(decide(orders, hold_id, row_version=seen).state)
        except HoldDecidedError as err:
            said.append(str(err))

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(said) == ["approved", f"the hold {hold_id} is approved"]


# Why.


@pytest.mark.parametrize("reason", [None, "", "  "], ids=["none", "empty", "blank"])
def test_a_price_change_is_approved_without_a_reason(route: NewRoute, reason: str | None):
    _, orders, hold_id = low_and_high(route)

    assert decide(orders, hold_id, reason=reason).state == "approved"


@pytest.mark.parametrize("reason", [None, "", "  "], ids=["none", "empty", "blank"])
def test_a_rejection_needs_a_reason(route: NewRoute, reason: str | None):
    _, orders, hold_id = low_and_high(route)

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, approve=False, reason=reason)

    assert len(waiting(orders)) == 3


def test_approving_a_delete_needs_a_reason(route: NewRoute):
    shop, orders = Shop(), route(RULES)
    deliver(orders, shop, an_order(1001), an_order(1002))
    deliver(orders, shop, an_order(1001, amount="0.50"), slices=DAY)
    [hold_id] = waiting_holds(orders)

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, reason=None)
    decide(orders, hold_id, Part(rule="low"), reason=None)

    assert waiting(orders) == [("1002", "gone")]


@pytest.mark.parametrize("write_mode", ["changes", "replace_slice"])
def test_approving_what_the_mass_delete_guard_held_needs_a_reason(route: NewRoute, write_mode: str):
    shop, orders = Shop(), route(OVER_TWO, write_mode=write_mode)
    deliver(orders, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(orders, shop, an_order(1001), slices=DAY)
    [hold_id] = waiting_holds(orders)

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, reason=None)

    assert decide(orders, hold_id, reason="the shop closed").state == "approved"


def test_a_whole_delivery_that_deletes_nothing_is_approved_without_a_reason(route: NewRoute):
    orders = route({"approval": "every-delivery"})
    deliver(orders, Shop(), an_order(1001))
    [hold_id] = waiting_holds(orders)

    assert decide(orders, hold_id, reason=None).state == "approved"


def test_a_whole_delivery_that_deletes_needs_a_reason(route: NewRoute):
    shop, orders = Shop(), route({"approval": "every-delivery"})
    deliver(orders, shop, an_order(1001), an_order(1002))
    approve(orders)
    deliver_all(orders, shop)
    deliver(orders, shop, an_order(1001), slices=DAY)
    [hold_id] = waiting_holds(orders)

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, reason=None)


def test_a_whole_delivery_that_may_delete_unseen_needs_a_reason(route: NewRoute, database_url: str):
    shop, orders = Shop(), route(OVER_TWO, write_mode="replace_slice")
    first = deliver(orders, shop, an_order(1001), an_order(1002))
    with psycopg.connect(database_url) as connection:  # so what the slice has is not known
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [first])
    deliver(orders, shop, an_order(1001, amount="12.00"), slices=DAY)
    [hold_id] = waiting_holds(orders)
    assert [change.op for change in kept_changes(orders)] == ["upsert"]

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, reason=None)

    assert decide(orders, hold_id, reason="counted at the shop").state == "approved"
