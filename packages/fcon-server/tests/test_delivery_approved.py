"""An approved change goes only over the value the approver saw (approval-gate, design decision 8).

The destination, `gate_kit`'s `Shop`, is read again just before an approved write. How a value read
again compares with the one seen is tested in `test_gate_approved`; here is what the delivery then does.
"""

from collections.abc import Mapping
from dataclasses import dataclass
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
    deliver,
    deliver_all,
    kept_changes,
    matched,
    new_route,
    prices,
    send,
    waiting,
)
from server_kit import Ledger, an_order

from fcon_sdk.boundary.secrets import MASK, Redactor
from fcon_sdk.changes import ChangeBlock, Record
from fcon_sdk.core.gate_approved import CHANGED_SINCE
from fcon_server.delivery import listing, recording
from fcon_server.delivery.gate_host import CannotReadError, Written
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

AT_100: Mapping[str, Record | None] = {"1001#0": {"amount": "100.00"}}
NEITHER_THERE: Mapping[str, Record | None] = {"1001#0": None, "1002#0": None}
BY_HAND: Mapping[str, Record | None] = {"1001#0": {"amount": "150.00"}}


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def approved_price(route: NewRoute, settings: Mapping[str, str] = PRICE_MOVES) -> tuple[Shop, Ledger, UUID]:
    """A shop with order 1001 at 100.00, whose change to 200.00 was approved; gives the delivery that sends it."""
    shop, prices_out = Shop(has=AT_100), route(settings)
    delivery_id = deliver(prices_out, shop, *prices(o1001="200.00"))
    return shop, prices_out, approve(prices_out) or delivery_id


def outcomes(route: Ledger, delivery_id: UUID) -> tuple[str, listing.Counts]:
    """The delivery's state and counts."""
    shown = route.run(lambda tx: listing.deliveries(tx, listing.route_name(tx, route.route_id)))
    [delivery] = [each for each in shown.deliveries if each.id == delivery_id]
    return delivery.state, delivery.counts


# One change at a time.


@pytest.mark.parametrize("has", [AT_100, {}, None], ids=["as-seen", "of-another-record-only", "cannot-be-read"])
def test_an_approved_change_goes_over_a_value_not_known_to_have_changed(
    route: NewRoute, has: Mapping[str, Record | None] | None
):
    shop, prices_out, released = approved_price(route)
    shop.has = has

    send(prices_out, shop, prices_out.started(released))

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1001")], [])


def test_a_change_waits_again_when_its_value_changed_since_it_was_approved(route: NewRoute):
    shop, prices_out, released = approved_price(route)
    shop.has = BY_HAND

    send(prices_out, shop, prices_out.started(released))

    [change] = kept_changes(prices_out)
    assert (shop.got, waiting(prices_out)) == ([], [("1001", "price-moves")])
    assert (change.current, change.known_from, change.why) == ({"amount": "150.00"}, "destination", CHANGED_SINCE)
    assert outcomes(prices_out, released) == ("applied", listing.Counts(waiting_approval=1))
    assert matched(prices_out, released) == {}


def test_a_change_approved_once_more_goes_over_the_new_value(route: NewRoute):
    shop, prices_out, released = approved_price(route)
    shop.has = BY_HAND
    send(prices_out, shop, prices_out.started(released))

    approve(prices_out)
    deliver_all(prices_out, shop)

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1001")], [])


def test_a_change_the_destination_has_already_is_recorded_and_not_sent(route: NewRoute):
    shop, prices_out, released = approved_price(route)
    shop.has = {"1001#0": an_order(1001, amount="200.00")}

    send(prices_out, shop, prices_out.started(released))

    assert (shop.got, waiting(prices_out)) == ([], [])
    assert outcomes(prices_out, released) == ("applied", listing.Counts(already_current=1))


def test_the_other_approved_changes_go_when_one_changed(route: NewRoute):
    shop, prices_out = Shop(has=NEITHER_THERE), route({"approval": "every-record"})
    deliver(prices_out, shop, *prices(o1001="200.00", o1002="7.00"))
    released = approve(prices_out)
    assert released is not None
    shop.has = {**NEITHER_THERE, "1001#0": {"amount": "150.00"}}

    send(prices_out, shop, prices_out.started(released))

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1002")], [("1001", None)])


def test_an_approved_change_is_not_sent_when_the_destination_cannot_answer(route: NewRoute):
    shop, prices_out, released = approved_price(route)
    shop.cannot_read = True

    with pytest.raises(CannotReadError, match="the shop is closed"):
        send(prices_out, shop, prices_out.started(released))

    assert shop.got == []


def test_a_secret_read_again_is_masked_before_it_is_kept(route: NewRoute):
    shop, prices_out, released = approved_price(route)
    shop.mask = Redactor(["warehouse-token-1"])
    shop.has = {"1001#0": {"amount": "warehouse-token-1"}}

    send(prices_out, shop, prices_out.started(released))

    assert [each.current for each in kept_changes(prices_out)] == [{"amount": MASK}]


class ClosesOnce(Shop):
    """A shop that closes before it takes its first write."""

    is_closed = True

    def write(self, block: ChangeBlock) -> Written:
        if self.is_closed:
            self.is_closed = False
            raise OSError("the line dropped")
        return super().write(block)


def test_a_change_that_waits_again_is_neither_held_twice_nor_sent_by_the_next_attempt(route: NewRoute):
    shop, prices_out = ClosesOnce(has=NEITHER_THERE), route({"approval": "every-record"})
    deliver(prices_out, shop, *prices(o1001="200.00", o1002="7.00"))
    released = approve(prices_out)
    assert released is not None
    first = prices_out.started(released)
    shop.has = {**NEITHER_THERE, "1001#0": {"amount": "100.00"}}
    with pytest.raises(OSError, match="the line dropped"):
        send(prices_out, shop, first)
    prices_out.run(lambda tx: recording.fail(tx, first, "passing", "the line dropped"))

    send(prices_out, shop, prices_out.started(released))

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1002")], [("1001", None)])


@dataclass(frozen=True)
class Row:
    key: str
    waits_for: str


def still_waiting(route: Ledger) -> list[tuple[str, str]]:
    query = """SELECT key, waits_for FROM fcon.waiting_record WHERE tenant_id = %(tenant_id)s
        AND route_id = %(id)s AND state = 'waiting' ORDER BY created_at, id"""
    return [(row.key, row.waits_for) for row in route.run(lambda tx: tx.fetch_all(Row, query, {"id": route.route_id}))]


def test_what_is_behind_a_change_that_waits_again_waits_again_too(route: NewRoute):
    shop, prices_out = Shop(has=AT_100), route(PRICE_MOVES)
    deliver(prices_out, shop, *prices(o1001="200.00"))
    deliver(prices_out, shop, *prices(o1001="210.00"))
    approve(prices_out)
    shop.has = BY_HAND

    deliver_all(prices_out, shop)
    assert (shop.got, still_waiting(prices_out)) == ([], [("1001", "approval"), ("1001", "earlier")])

    approve(prices_out)
    deliver_all(prices_out, shop)
    assert (len(shop.got), still_waiting(prices_out)) == (2, [])


def test_a_group_that_waits_again_still_has_its_later_changes_behind_it(route: NewRoute):
    shop = Shop(has={"1001#0": {"amount": "100.00", "note": "dairy"}})
    orders = route({"approval": "by-group", "approval-group": "note"})
    deliver(orders, shop, {**an_order(1001), "note": "dairy"})
    approve(orders)
    shop.has = {"1001#0": {"amount": "150.00", "note": "dairy"}}
    deliver_all(orders, shop)

    deliver(orders, shop, {**an_order(1002), "note": "dairy"})

    assert still_waiting(orders) == [("1001", "approval"), ("1002", "earlier")]


# A delivery approved as one.

EVERY_DELIVERY = {"approval": "every-delivery"}


def test_one_changed_record_sends_the_whole_delivery_back_to_wait(route: NewRoute):
    shop, prices_out = Shop(has=NEITHER_THERE), route({**EVERY_DELIVERY, "batch-size": "1"})
    delivery_id = deliver(prices_out, shop, *prices(o1001="200.00", o1002="7.00"))
    approve(prices_out)
    shop.has = {**NEITHER_THERE, "1002#0": {"amount": "9.00"}}

    state = send(prices_out, shop, prices_out.started(delivery_id))

    assert (state, shop.got) == ("held", [])
    assert [(each.key, each.why) for each in kept_changes(prices_out)] == [("1001", None), ("1002", CHANGED_SINCE)]
    shown = prices_out.run(lambda tx: listing.deliveries(tx, listing.route_name(tx, prices_out.route_id)))
    assert [each.reason for each in shown.deliveries] == [CHANGED_SINCE]


def test_a_delivery_sent_back_goes_once_approved_again(route: NewRoute):
    shop, prices_out, delivery_id = approved_price(route, EVERY_DELIVERY)
    shop.has = BY_HAND
    send(prices_out, shop, prices_out.started(delivery_id))
    approve(prices_out)

    state = send(prices_out, shop, prices_out.started(delivery_id))

    assert (state, shop.got) == ("applied", [("upsert", "1001")])


def test_what_the_destination_has_already_of_an_approved_delivery_is_recorded_and_not_sent(route: NewRoute):
    shop, prices_out = Shop(has={}), route(EVERY_DELIVERY)
    delivery_id = deliver(prices_out, shop, *prices(o1001="200.00", o1002="7.00"))
    approve(prices_out)
    shop.has = {"1002#0": an_order(1002, amount="7.00")}

    send(prices_out, shop, prices_out.started(delivery_id))

    assert shop.got == [("upsert", "1001")]
    assert outcomes(prices_out, delivery_id) == ("applied", listing.Counts(applied=1, already_current=1))


def replacing(route: NewRoute, settings: Mapping[str, str]) -> Ledger:
    return route(settings, write_mode="replace_slice")


def test_an_approved_replacement_of_a_slice_is_sent_whole_with_what_is_there_already(route: NewRoute):
    shop, price_list = Shop(has=AT_100), replacing(route, {**EVERY_DELIVERY, **NO_LIMITS})
    delivery_id = deliver(price_list, shop, *prices(o1001="200.00", o1002="7.00"))
    approve(price_list)
    shop.has = {"1001#0": an_order(1001, amount="200.00")}

    send(price_list, shop, price_list.started(delivery_id))

    assert shop.got == [("upsert", "1001"), ("upsert", "1002")]


@pytest.mark.parametrize(
    "now", [{"amount": "100.00", "note": "by hand"}, {"amount": "100.00", "note": None}], ids=["added", "as-it-was"]
)
def test_an_approved_replacement_waits_again_when_a_field_it_would_clear_changed(
    route: NewRoute, now: Mapping[str, object]
):
    seen: Mapping[str, Record | None] = {"1001#0": {"amount": "100.00", "note": None}}
    shop, price_list = Shop(has=seen), replacing(route, {**EVERY_DELIVERY, **NO_LIMITS})
    delivery_id = deliver(price_list, shop, *prices(o1001="200.00"))
    approve(price_list)
    shop.has = {"1001#0": dict(now)}

    state = send(price_list, shop, price_list.started(delivery_id))

    changed = now["note"] is not None
    assert (state == "held", bool(shop.got)) == (changed, not changed)


def test_a_replacement_sent_back_still_shows_the_records_it_removes(route: NewRoute):
    shop, price_list = Shop(), replacing(route, OVER_TWO)
    deliver(price_list, shop, *(an_order(each) for each in range(1001, 1005)))
    delivery_id = deliver(price_list, shop, an_order(1001, amount="11.00"), slices=DAY)
    approve(price_list)
    shop.has = {"1001#0": {"amount": "12.00"}}

    state = send(price_list, shop, price_list.started(delivery_id))

    found = kept_changes(price_list)
    assert (state, [each.role for each in found]) == ("held", ["sent", "removed", "removed", "removed"])
    assert found[0].why == CHANGED_SINCE
