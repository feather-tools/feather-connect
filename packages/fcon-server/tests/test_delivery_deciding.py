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
    PRICE_MOVES,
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
    Covered,
    Decided,
    DecisionNeedsReasonError,
    HoldDecidedError,
    MixedApprovalError,
    NoSuchHoldError,
    NotDecidedInPartError,
)
from fcon_server.delivery.hold_changes import Place
from fcon_server.delivery.parts import Group, NothingOfItWaitsError, Part, waiting_of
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


# A group of a hold, by the route's group field.


BY_DEPARTMENT = {**RULES, "approval-group": "department"}


def group_of(orders: Ledger, hold_id: UUID, key: str, field: str = "department") -> Part:
    """The group of the hold that this order is in, named by where the order is kept."""
    [place] = [each.place for each in orders.run(lambda tx: waiting_of(tx, hold_id, locked=False)) if each.key == key]
    assert place is not None
    return Part(group=Group(field, place))


def dairy_and_bakery(route: NewRoute) -> tuple[Shop, Ledger, UUID]:
    """A hold of order 1001 of the dairy department and 1002 and 1003 of the bakery's, each too high."""
    shop, orders = Shop(), route(BY_DEPARTMENT)
    dairy = {**an_order(1001, amount="200.00"), "department": "dairy"}
    bakery = [{**an_order(each, amount="300.00"), "department": "bakery"} for each in (1002, 1003)]
    deliver(orders, shop, dairy, *bakery)
    [hold_id] = waiting_holds(orders)
    return shop, orders, hold_id


def test_one_group_is_approved_and_the_others_wait_on(route: NewRoute):
    shop, orders, hold_id = dairy_and_bakery(route)

    decided = decide(orders, hold_id, group_of(orders, hold_id, "1001"))
    deliver_all(orders, shop)

    assert (shop.got, decided.left) == ([("upsert", "1001")], 2)
    assert [key for key, _ in waiting(orders)] == ["1002", "1003"]


def test_a_group_is_named_by_any_of_its_changes(route: NewRoute):
    _, orders, hold_id = dairy_and_bakery(route)
    first, last = (group_of(orders, hold_id, key) for key in ("1002", "1003"))

    assert covered(orders, hold_id, first) == covered(orders, hold_id, last)
    assert decide(orders, hold_id, last).left == 1


def test_a_group_the_hold_or_the_route_does_not_have_is_refused(route: NewRoute):
    _, orders, hold_id = dairy_and_bakery(route)
    of_another_field = group_of(orders, hold_id, "1001", "amount")
    of_no_change = Part(group=Group("department", Place(0, UUID(int=7), 0)))
    decided = group_of(orders, hold_id, "1001")
    decide(orders, hold_id, decided)

    for part in (of_another_field, of_no_change, decided):
        with pytest.raises(NothingOfItWaitsError):
            decide(orders, hold_id, part)

    assert len(waiting(orders)) == 2


def test_a_group_named_with_a_rule_is_what_both_fit(route: NewRoute):
    orders = route(BY_DEPARTMENT)
    low, high = an_order(1001, amount="0.50"), an_order(1002, amount="200.00")
    deliver(orders, Shop(), {**low, "department": "dairy"}, {**high, "department": "bakery"})
    [hold_id] = waiting_holds(orders)
    dairy = group_of(orders, hold_id, "1001")

    with pytest.raises(NothingOfItWaitsError):
        decide(orders, hold_id, replace(dairy, rule="high"))

    assert decide(orders, hold_id, replace(dairy, rule="low")).left == 1


def test_what_a_group_would_decide_names_it_as_the_page_does(route: NewRoute):
    _, orders, hold_id = dairy_and_bakery(route)
    dairy = group_of(orders, hold_id, "1001")
    seeing = replace(approver(orders), may_see_personal_data=True)

    seen = deciding.covered(orders.store, seeing, hold_id, dairy)
    unseen = covered(orders, hold_id, dairy)

    assert (seen.group and seen.group.says, seen.number, seen.new) == ("dairy", 2, 1)
    assert (unseen.group and unseen.group.says, unseen.number) == (None, 2)


def test_a_group_of_a_hold_too_big_to_group_is_not_named(route: NewRoute, monkeypatch: pytest.MonkeyPatch):
    _, orders, hold_id = dairy_and_bakery(route)
    monkeypatch.setattr(deciding, "MOST_READ", 2)

    found = covered(orders, hold_id, group_of(orders, hold_id, "1002"))

    assert (found.changes, found.group, found.number) == (2, None, None)


def test_a_group_is_none_of_a_route_that_groups_by_slice(route: NewRoute):
    _, orders, hold_id = low_and_high(route)

    with pytest.raises(NothingOfItWaitsError):
        decide(orders, hold_id, group_of(orders, hold_id, "1001", "slice"))


def test_the_changes_no_rule_holds_are_a_part_too(route: NewRoute):
    orders = route({"approval": "every-record", **PRICE_MOVES, **NO_LIMITS})
    deliver(orders, Shop(), an_order(1001), an_order(1002))
    [hold_id] = waiting_holds(orders)

    assert decide(orders, hold_id, Part(rule="-")).left == 0


# Deletes are not approved together with other changes, unless both are named.


def a_price_and_two_deletes(route: NewRoute) -> tuple[Shop, Ledger, UUID]:
    """A hold of a price too low for order 1001 and the deletes of 1002 and 1003."""
    shop, orders = Shop(), route(RULES)
    deliver(orders, shop, *(an_order(each) for each in (1001, 1002, 1003)))
    shop.written.clear()
    deliver(orders, shop, an_order(1001, amount="0.50"), slices=DAY)
    [hold_id] = waiting_holds(orders)
    return shop, orders, hold_id


def test_a_price_and_deletes_are_not_approved_in_one_go(route: NewRoute):
    _, orders, hold_id = a_price_and_two_deletes(route)

    with pytest.raises(MixedApprovalError, match="1 change and 2 deletes"):
        decide(orders, hold_id)

    assert len(waiting(orders)) == 3


def test_the_change_is_approved_alone_and_the_deletes_wait_on(route: NewRoute):
    shop, orders, hold_id = a_price_and_two_deletes(route)

    decide(orders, hold_id, Part(kinds=frozenset({"changes"})), reason=None)
    deliver_all(orders, shop)

    assert (shop.got, [key for key, _ in waiting(orders)]) == ([("upsert", "1001")], ["1002", "1003"])


def test_the_deletes_are_approved_on_their_own_with_a_reason(route: NewRoute):
    shop, orders, hold_id = a_price_and_two_deletes(route)
    deletes = Part(kinds=frozenset({"deletes"}))

    with pytest.raises(DecisionNeedsReasonError):
        decide(orders, hold_id, deletes, reason=None)
    decide(orders, hold_id, deletes)
    deliver_all(orders, shop)

    assert (shop.got, waiting(orders)) == ([("delete", "1002"), ("delete", "1003")], [("1001", "low")])


def test_both_kinds_named_are_approved_together(route: NewRoute):
    _, orders, hold_id = a_price_and_two_deletes(route)

    assert decide(orders, hold_id, Part(kinds=frozenset({"changes", "deletes"}))).left == 0


def test_all_of_a_hold_is_rejected_whatever_its_kinds(route: NewRoute):
    _, orders, hold_id = a_price_and_two_deletes(route)

    assert decide(orders, hold_id, approve=False).state == "rejected"


def test_a_kind_the_part_has_none_of_is_refused(route: NewRoute):
    _, orders, hold_id = low_and_high(route)

    with pytest.raises(NothingOfItWaitsError):
        decide(orders, hold_id, Part(kinds=frozenset({"deletes"})))


def a_whole_delivery_that_deletes(route: NewRoute) -> tuple[Ledger, UUID]:
    """A delivery held as one: order 1001 changed, 1002 deleted."""
    shop, orders = Shop(), route({"approval": "every-delivery"})
    deliver(orders, shop, an_order(1001), an_order(1002))
    approve(orders)
    deliver_all(orders, shop)
    deliver(orders, shop, an_order(1001, amount="12.00"), slices=DAY)
    [hold_id] = waiting_holds(orders)
    return orders, hold_id


def test_a_whole_deliverys_deletes_are_named_when_its_kinds_are(route: NewRoute):
    orders, hold_id = a_whole_delivery_that_deletes(route)

    with pytest.raises(MixedApprovalError, match="deletes"):
        decide(orders, hold_id, Part(kinds=frozenset({"changes"})))
    with pytest.raises(NotDecidedInPartError):
        decide(orders, hold_id, Part(kinds=frozenset({"deletes"})))

    assert decide(orders, hold_id, Part(kinds=frozenset({"changes", "deletes"}))).state == "approved"


# What a decision would do, before it is made.


def covered(route: Ledger, hold_id: UUID, part: Part | None = None, row_version: int | None = None) -> Covered:
    return deciding.covered(route.store, approver(route), hold_id, part or Part(), row_version)


def test_what_a_decision_covers_is_said_before_it_is_made_and_nothing_changes(route: NewRoute):
    _, orders, hold_id = a_price_and_two_deletes(route)
    before = hold(orders, hold_id)

    assert covered(orders, hold_id) == Covered(changes=1, deletes=2, waiting=3)
    assert covered(orders, hold_id, Part(rule="low")) == Covered(changes=1, deletes=0, waiting=3)
    assert (hold(orders, hold_id), len(waiting(orders))) == (before, 3)


def test_a_whole_delivery_is_covered_whole(route: NewRoute):
    orders, hold_id = a_whole_delivery_that_deletes(route)

    assert covered(orders, hold_id) == Covered(changes=1, deletes=1, waiting=2, is_whole=True)
    with pytest.raises(NotDecidedInPartError):
        covered(orders, hold_id, Part(rule="low"))


def test_what_a_decided_hold_or_one_no_one_has_covers_is_refused(route: NewRoute):
    _, orders, hold_id = low_and_high(route)
    seen = hold(orders, hold_id).row_version
    decide(orders, hold_id, Part(rule="high"))

    with pytest.raises(ChangedBySomeoneElseError):
        covered(orders, hold_id, row_version=seen)
    decide(orders, hold_id)
    with pytest.raises(HoldDecidedError):
        covered(orders, hold_id)
    with pytest.raises(NoSuchHoldError):
        covered(orders, orders.route_id)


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
        decide(orders, hold_id, Part(rule="gone"), reason=None)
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
    assert covered(orders, hold_id) == Covered(changes=1, deletes=0, waiting=1, is_whole=True, may_delete_unseen=True)

    with pytest.raises(DecisionNeedsReasonError, match="needs a reason"):
        decide(orders, hold_id, reason=None)

    assert decide(orders, hold_id, reason="counted at the shop").state == "approved"
