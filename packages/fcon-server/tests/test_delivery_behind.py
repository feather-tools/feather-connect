"""What follows a waiting change waits behind it, and goes once that one is decided (approval-gate, design decision 7).

Orders are sealed by day into a route whose rule holds an amount that moves more than 30%, or whose
notes are approved as groups, and delivered through `gate_kit`'s host, `Shop`.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from gate_kit import (
    DAY,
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
    resend_all,
    send,
    waiting_holds,
)
from server_kit import Ledger, an_order

from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.changes import Change, ChangeBlock
from fcon_sdk.core.keys import change_id
from fcon_server.delivery import deciding, ledger, listing, operating, recording, sending, starting
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

BY_NOTE = {"approval": "by-group", "approval-group": "note"}


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


@dataclass(frozen=True)
class Row:
    key: str
    waits_for: str
    state: str


def rows(route: Ledger) -> list[tuple[str, str, str]]:
    """The route's waiting records, oldest first: each key, what it waits for and its state."""
    query = """SELECT key, waits_for, state FROM fcon.waiting_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s ORDER BY created_at, id"""
    found = route.run(lambda tx: tx.fetch_all(Row, query, {"id": route.route_id}))
    return [(each.key, each.waits_for, each.state) for each in found]


def still_waiting(route: Ledger) -> list[tuple[str, str]]:
    return [(key, waits_for) for key, waits_for, state in rows(route) if state == "waiting"]


def amounts(shop: Shop) -> list[tuple[str, object]]:
    """Each order the shop was sent, with its amount, in order."""
    return [(each.key, (each.record or {}).get("amount")) for block in shop.written for each in block.changes]


def noted(order_id: int, note: str, amount: str = "10.00") -> dict[str, object]:
    return {**an_order(order_id, amount=amount), "note": note}


def a_waiting_price(route: NewRoute, **settings: str) -> tuple[Shop, Ledger]:
    """A route whose shop has order 1001 at 100.00, where its change to 200.00 waits."""
    shop, prices_out = Shop(has={"1001#0": {"amount": "100.00"}}), route({**PRICE_MOVES, **settings})
    deliver(prices_out, shop, *prices(o1001="200.00"))
    return shop, prices_out


def by_note(route: NewRoute) -> tuple[Shop, Ledger]:
    """A route approved by note, whose order 1001 waits in the group `dairy`."""
    shop, orders = Shop(), route(BY_NOTE)
    deliver(orders, shop, noted(1001, "dairy"))
    return shop, orders


# What waits behind.


def test_a_later_change_of_a_waiting_record_waits_behind_it_and_others_go(route: NewRoute):
    shop, prices_out = a_waiting_price(route)

    deliver(prices_out, shop, *prices(o1001="120.00", o1002="5.00"))

    assert amounts(shop) == [("1002", "5.00")]
    assert still_waiting(prices_out) == [("1001", "approval"), ("1001", "earlier")]


def test_what_waits_behind_is_counted_by_its_delivery(route: NewRoute):
    shop, prices_out = a_waiting_price(route)

    delivery_id = deliver(prices_out, shop, *prices(o1001="120.00"))

    shown = prices_out.run(lambda tx: listing.deliveries(tx, listing.route_name(tx, prices_out.route_id)))
    [delivery] = [each for each in shown.deliveries if each.id == delivery_id]
    assert (delivery.state, delivery.counts.waiting_earlier) == ("applied", 1)


def test_a_change_behind_is_kept_nowhere_but_in_its_version(route: NewRoute):
    shop, prices_out = a_waiting_price(route)

    deliver(prices_out, shop, *prices(o1001="120.00"))

    assert [(each.record or {})["amount"] for each in kept_changes(prices_out)] == ["200.00"]


def test_a_record_moved_to_another_slice_waits_behind_its_waiting_change(route: NewRoute):
    shop, prices_out = a_waiting_price(route)

    deliver(prices_out, shop, an_order(1001, day="2026-10-19", amount="110.00"))

    assert (amounts(shop), still_waiting(prices_out)) == ([], [("1001", "approval"), ("1001", "earlier")])


def test_a_route_that_needs_no_approval_any_more_keeps_what_is_behind_a_waiting_change_behind_it(
    route: NewRoute, set_setting: Callable[[Context, UUID, str, str], None]
):
    shop, prices_out = a_waiting_price(route)
    set_setting(prices_out.tenant, prices_out.route_id, "approval", "never")

    deliver(prices_out, shop, *prices(o1001="120.00", o1002="5.00"))

    assert (amounts(shop), still_waiting(prices_out)[1:]) == ([("1002", "5.00")], [("1001", "earlier")])


def test_a_mass_delete_leaves_out_of_its_count_what_waits_behind(route: NewRoute):
    shop, prices_out = Shop(), route({**OVER_TWO, "approval-rule.low": "amount < 1.00"})
    deliver(prices_out, shop, *(an_order(each) for each in range(1001, 1005)))
    deliver(prices_out, shop, *prices(o1002="0.50"))

    deliver(prices_out, shop, an_order(1001), slices=DAY)

    assert still_waiting(prices_out) == [("1002", "approval"), ("1002", "earlier")]


# A group.


def test_a_later_change_of_a_waiting_group_waits_behind_it(route: NewRoute):
    shop, orders = by_note(route)

    deliver(orders, shop, noted(1002, "dairy"), noted(1003, "bakery"))

    assert still_waiting(orders) == [("1001", "approval"), ("1002", "earlier"), ("1003", "approval")]
    assert len(waiting_holds(orders)) == 2


class CountingShop(Shop):
    """A shop whose route's table transform writes on each record how many records its block has."""

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        shaped = super().shape(block, preconditions)
        rows = str(len(block.changes))
        return replace(
            shaped, pieces=tuple(replace(each, record={**(each.record or {}), "rows": rows}) for each in shaped.pieces)
        )


def test_a_delivery_judged_whole_is_shaped_without_what_waits_behind_a_group(route: NewRoute):
    settings = {"approval-group": "note", "approval-rule.low": "amount < 2.00, hold group", **OVER_TWO}
    shop, orders = CountingShop(), route(settings, table_transforms=[{"name": "count"}])
    deliver(orders, shop, noted(1001, "dairy", amount="1.00"))

    deliver(orders, shop, noted(1002, "dairy"), noted(1003, "bakery"))

    assert (shop.got, [(each.record or {})["rows"] for each in shop.written[-1].changes]) == (
        [("upsert", "1003")],
        ["1"],
    )
    assert still_waiting(orders) == [("1001", "approval"), ("1002", "earlier")]


class AloneInDairyShop(Shop):
    """A shop whose route's table transform puts a record alone in its block under the note dairy."""

    def shape(self, block: ChangeBlock, preconditions: frozenset[str]) -> ShapedBlock:
        shaped = super().shape(block, preconditions)
        if len(block.changes) != 1:
            return shaped
        dairy = tuple(replace(each, record={**(each.record or {}), "note": "dairy"}) for each in shaped.pieces)
        return replace(shaped, pieces=dairy)


def test_a_record_that_falls_into_a_waiting_group_once_shaped_again_waits_behind_it_too(route: NewRoute):
    settings = {"approval-group": "note", "approval-rule.low": "amount < 2.00, hold group", **OVER_TWO}
    shop, orders = AloneInDairyShop(), route(settings, table_transforms=[{"name": "alone-in-dairy"}])
    deliver(orders, shop, noted(1001, "dairy", amount="1.00"))

    deliver(orders, shop, noted(1002, "dairy"), noted(1003, "bakery"))

    assert (shop.got, still_waiting(orders)) == ([], [("1001", "approval"), ("1002", "earlier"), ("1003", "earlier")])


def test_a_later_change_of_a_record_behind_a_group_waits_with_it(route: NewRoute):
    shop, orders = by_note(route)
    deliver(orders, shop, noted(1002, "dairy"))

    deliver(orders, shop, noted(1002, "bakery"))

    assert still_waiting(orders) == [("1001", "approval"), ("1002", "earlier"), ("1002", "earlier")]


def test_a_group_of_another_slice_does_not_wait_behind(route: NewRoute):
    shop, orders = by_note(route)

    deliver(orders, shop, {**an_order(1002, day="2026-10-19"), "note": "dairy"})

    assert still_waiting(orders) == [("1001", "approval"), ("1002", "approval")]


def test_a_delete_waits_behind_the_group_its_record_has_at_the_destination(
    route: NewRoute, set_setting: Callable[[Context, UUID, str, str], None]
):
    shop, orders = Shop(has={"1002#0": {"note": "dairy"}}), route({**BY_NOTE, "approval": "never"})
    deliver(orders, shop, noted(1002, "dairy"))
    set_setting(orders.tenant, orders.route_id, "approval", "by-group")
    deliver(orders, shop, noted(1001, "dairy"), noted(1002, "dairy"))

    deliver(orders, shop, noted(1001, "dairy"), slices=DAY)

    assert still_waiting(orders) == [("1001", "approval"), ("1002", "earlier")]


# Once the one in front is decided.


def test_after_an_approval_the_change_behind_goes_after_it(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    deliver(prices_out, shop, *prices(o1001="210.00"))

    approve(prices_out)
    deliver_all(prices_out, shop)

    assert amounts(shop) == [("1001", "200.00"), ("1001", "210.00")]
    assert still_waiting(prices_out) == []


def test_after_a_rejection_the_newest_change_behind_goes_and_the_others_are_replaced(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    deliver(prices_out, shop, *prices(o1001="130.00"))
    deliver(prices_out, shop, *prices(o1001="120.00"))

    reject(prices_out)
    deliver_all(prices_out, shop)

    assert amounts(shop) == [("1001", "120.00")]
    assert [state for _, _, state in rows(prices_out)] == ["set_aside", "replaced", "released"]


def test_a_change_behind_waits_until_every_piece_of_the_record_in_front_is_decided(route: NewRoute):
    def lines(change: Change) -> list[Change]:
        return [
            replace(change, change_id=change_id(change.key, n), record={**(change.record or {}), "note": note})
            for n, note in enumerate(("dairy", "bakery"))
        ]

    shop, orders = Shop(shape_of=lines), route(BY_NOTE)
    deliver(orders, shop, an_order(1001))
    deliver(orders, shop, an_order(1001, amount="11.00"))
    first, second = waiting_holds(orders)

    deciding.decide(orders.store, approver(orders), first, approve=True, reason="fine")
    assert still_waiting(orders) == [("1001", "approval"), ("1001", "earlier")]

    deciding.decide(orders.store, approver(orders), second, approve=True, reason="fine")
    assert still_waiting(orders) == []


def test_a_group_decided_as_the_change_behind_it_was_judged_lets_it_go_at_once(route: NewRoute):
    shop, orders = by_note(route)
    attempt = orders.started(orders.seal(noted(1002, "dairy")))
    answer = judged(orders, shop, attempt)
    reject(orders)

    answer.send(sending.BlockToSend(0, maybe_sent=False))

    assert rows(orders)[1:] == [("1002", "earlier", "released")]


def test_a_change_behind_that_must_wait_itself_waits_once_released(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    deliver(prices_out, shop, *prices(o1001="300.00"))

    reject(prices_out)
    deliver_all(prices_out, shop)

    assert (amounts(shop), still_waiting(prices_out)) == ([], [("1001", "approval")])


def test_a_restart_replaces_what_waits_behind_too(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    deliver(prices_out, shop, *prices(o1001="120.00"))

    prices_out.run(lambda tx: starting.start_route(tx, prices_out.route_id, "restarted"))

    assert {state for _, _, state in rows(prices_out)} == {"replaced"}


# Tried again.


def test_an_attempt_tried_again_neither_takes_a_change_out_twice_nor_sends_it(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    delivery_id = prices_out.seal(*prices(o1001="120.00", o1002="5.00"))
    first = prices_out.started(delivery_id)
    judged(prices_out, shop, first).count()  # it reads the block, which takes 1001 out
    prices_out.run(lambda tx: recording.fail(tx, first, "passing", "cut short"))
    reject(prices_out)

    send(prices_out, shop, prices_out.started(delivery_id))

    assert (amounts(shop), rows(prices_out)[1:]) == ([("1002", "5.00")], [("1001", "earlier", "released")])


def test_an_older_change_sent_again_does_not_wait_behind_a_newer_one(route: NewRoute):
    shop, prices_out = Shop(has={"1001#0": {"amount": "100.00"}}, refuses={"1001"}), route(PRICE_MOVES)
    deliver(prices_out, shop, *prices(o1001="110.00"))
    deliver(prices_out, shop, *prices(o1001="200.00"))
    shop.refuses.clear()

    resend_all(prices_out)
    deliver_all(prices_out, shop)

    assert amounts(shop)[1:] == [("1001", "110.00")]
    assert still_waiting(prices_out) == [("1001", "approval")]


def test_a_record_of_a_slices_state_can_wait_and_be_sent_again_as_often_as_needed(route: NewRoute):
    shop, prices_out = a_waiting_price(route)
    skipped = prices_out.seal(*prices(o1001="300.00"))
    prices_out.run(lambda tx: operating.catch_up_after(tx, ledger.read(tx, skipped)))
    prices_out.run(lambda tx: operating.skip(tx, skipped, "its slice goes as it is instead"))
    deliver_all(prices_out, shop)
    assert still_waiting(prices_out) == [("1001", "approval"), ("1001", "earlier")]

    reject(prices_out)
    deliver_all(prices_out, shop)
    assert still_waiting(prices_out) == [("1001", "approval")]
    reject(prices_out)
    resend_all(prices_out)
    deliver_all(prices_out, shop)

    assert [(each.record or {})["amount"] for each in kept_changes(prices_out)][-1] == "300.00"
