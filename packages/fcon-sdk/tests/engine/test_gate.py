"""The approval gate of the in-memory engine (engine/gate.py): what of a delivery waits, why, and what goes.

The rules themselves are tested with `core.gate` and `core.gate_judging`; here, that the engine
judges a delivery as a worker does: its pieces as they would be sent, against what is at the destination.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

import fcon_sdk as fc
from fcon_sdk.changes import Record
from fcon_sdk.connectors import Deletes
from fcon_sdk.engine import ControlledClock, EngineSettings, MemoryEngine, RunResult
from fcon_sdk.testing import MemoryDestination, MemorySource


def _item(item: int, price: str = "100.00", *, store: int = 12, changed: int = 1, **more: object) -> dict[str, object]:
    return {"item": item, "price": Decimal(price), "store": store, "changed": changed, **more}


class Shop:
    """The prices of a shop, sent by one engine to one route: each `run` reads and delivers once."""

    def __init__(self, tills: fc.Route | None = None, *items: Mapping[str, object], block_size: int = 500) -> None:
        self.source = MemorySource(items or (_item(1001), _item(1002)), key="item", cursor="changed")
        prices = fc.Dataset(
            "prices", source=self.source, key="item", change=fc.Cursor("changed"), partition=fc.ByValue("store")
        )
        self.flow = fc.Flow("price-sync", prices, to=[tills or fc.Route(MemoryDestination("tills"))])
        self.engine = MemoryEngine(ControlledClock(), EngineSettings(block_size=block_size))
        self._changed = 1

    @property
    def tills(self) -> MemoryDestination:
        """The destination, with what it has."""
        connector = self.flow.route("tills").connector
        assert isinstance(connector, MemoryDestination)
        return connector

    def run(self) -> RunResult:
        """One run of the flow."""
        return self.engine.run(self.flow)

    def change(self, item: int, price: str, *, store: int = 12, **more: object) -> None:
        """The item has this price at the source from now on, changed after all before it."""
        self._changed += 1
        self.source.put(_item(item, price, store=store, changed=self._changed, **more))


def _route(approval: fc.Approval | None = None, tills: MemoryDestination | None = None) -> fc.Route:
    return fc.Route(tills or MemoryDestination("tills"), approval=approval)


MOVES = fc.Approval(rules={"price-moves": "price moves over 30%"})


def _sent(result: RunResult) -> list[tuple[str, str]]:
    return [(each.op, each.key) for each in result.received("tills")]


def _waits(result: RunResult) -> list[tuple[str, str, str]]:
    return [(each.key, each.op, each.reason) for each in result.holds("tills")]


def _full_shop(route: fc.Route | None = None) -> Shop:
    """A shop whose tills have its 20 items, 1001 to 1020."""
    shop = Shop(route, *(_item(item) for item in range(1001, 1021)))
    shop.run()
    return shop


# -- what waits, and what goes -----------------------------------------------------------------------


def test_what_the_flows_precondition_holds_waits_and_the_rest_goes() -> None:
    shop = Shop(None, _item(1001), _item(1002, clearance=True))

    @shop.flow.route("tills").needs_approval
    def clearance_items(change: fc.Change) -> bool:
        return bool((change.record or {}).get("clearance"))

    result = shop.run()
    assert _sent(result) == [("upsert", "1001")]
    assert _waits(result) == [("1002", "upsert", "the flow's code says a person must approve it")]
    assert result.holds("tills")[0].rule == "clearance-items"


def test_a_price_that_moves_too_far_waits_beside_the_last_value_sent() -> None:
    shop = Shop(_route(MOVES))
    shop.run()
    shop.change(1001, "200.00")
    shop.change(1002, "110.00")
    result = shop.run()
    assert _sent(result) == [("upsert", "1002")]
    [hold] = result.holds("tills")
    assert (hold.key, hold.reason) == ("1001", "price moves from 100.00 to 200.00, more than 30%")
    assert hold.record is not None
    assert hold.current is not None
    assert (hold.record["price"], hold.current["price"], hold.current_is) == (
        Decimal("200.00"),
        Decimal("100.00"),
        "last sent",
    )


def test_a_record_new_at_the_destination_has_nothing_to_compare_and_goes() -> None:
    result = Shop(_route(MOVES)).run()
    assert (_sent(result), result.holds("tills")) == ([("upsert", "1001"), ("upsert", "1002")], [])


def test_a_mass_delete_waits_while_the_rest_goes() -> None:
    shop = _full_shop()
    for item in range(1002, 1012):
        shop.source.delete(str(item))
    shop.change(1001, "110.00")
    result = shop.run()
    assert _sent(result) == [("upsert", "1001")]
    assert {each.reason for each in result.holds("tills")} == {"would delete 10 of 20 records"}
    assert (len(result.holds("tills")), len(shop.tills.records)) == (10, 20)


def test_a_few_deletes_go() -> None:
    shop = _full_shop()
    for item in range(1002, 1011):
        shop.source.delete(str(item))
    assert (len(_sent(shop.run())), len(shop.tills.records)) == (9, 11)


def test_deletes_a_transform_asks_for_count_as_deletes() -> None:
    shop = _full_shop()

    @shop.flow.route("tills").transform
    def ended(change: fc.Change, ctx: fc.Context) -> object:
        return fc.Delete() if (change.record or {}).get("ended") else change

    for item in range(1001, 1011):
        shop.change(item, "100.00", ended=True)
    result = shop.run()
    assert (_sent(result), len(result.holds("tills"))) == ([], 10)


def test_a_record_that_moved_away_is_not_counted_in_its_old_slice() -> None:
    shop = _full_shop()
    for item in range(1011, 1021):
        shop.change(item, "100.00", store=14)
    shop.run()
    for item in range(1001, 1011):
        shop.source.delete(str(item))
    assert _waits(shop.run())[0] == ("1001", "delete", "would delete 10 of 10 records")


def test_nothing_is_counted_twice_by_a_record_sent_in_pieces() -> None:
    shop = Shop(None, *(_item(item) for item in range(1001, 1006)))

    @shop.flow.route("tills").transform
    def per_size(change: fc.Change, ctx: fc.Context) -> object:
        return change if change.op == "delete" else [change, change, change]

    shop.run()
    for item in range(1001, 1006):
        shop.source.delete(str(item))
    assert (len(_sent(shop.run())), shop.tills.records) == (15, {})


class KeepsDeletes(MemoryDestination):
    """Tills that never take a delete."""

    deletes: Deletes = "skip"


def test_deletes_the_destination_skips_are_no_mass_delete() -> None:
    shop = _full_shop(_route(tills=KeepsDeletes("tills")))
    for item in range(1001, 1021):
        shop.source.delete(str(item))
    result = shop.run()
    assert (result.holds("tills"), {each.status for each in result.ledger("tills")}) == ([], {"skipped"})


# -- the modes ---------------------------------------------------------------------------------------


def test_every_record_waits_on_its_own() -> None:
    result = Shop(_route(fc.Approval(mode="every-record"))).run()
    assert _sent(result) == []
    assert _waits(result) == [
        ("1001", "upsert", "every change needs approval"),
        ("1002", "upsert", "every change needs approval"),
    ]


def test_every_delivery_waits_as_one_and_holds_back_the_next() -> None:
    shop = Shop(_route(fc.Approval(mode="every-delivery")))
    shop.run()
    shop.change(1001, "110.00")
    result = shop.run()
    assert [(each.state, each.reason) for each in result.deliveries("tills")] == [
        ("held", "every delivery needs approval"),
        ("waiting", None),
    ]
    assert [(each.key, each.reason, each.behind) for each in result.holds("tills")] == [
        ("1001", "every delivery needs approval", 1),
        ("1002", "every delivery needs approval", 1),
    ]


def test_no_approval_lets_a_mass_delete_go() -> None:
    shop = _full_shop(_route(fc.Approval(mode="never")))
    for item in range(1001, 1021):
        shop.source.delete(str(item))
    assert (shop.run().holds("tills"), shop.tills.records) == ([], {})


def test_watching_holds_nothing_and_counts_what_would_have_waited() -> None:
    shop = Shop(_route(fc.Approval(mode="watch", rules={"price-moves": "price moves over 30%"})))
    shop.run()
    shop.change(1001, "200.00")
    result = shop.run()
    assert (_sent(result), result.holds("tills")) == ([("upsert", "1001")], [])
    assert result.deliveries("tills")[-1].matched == {"price-moves": 1}


def test_a_rule_that_holds_the_delivery_sends_nothing_of_it() -> None:
    shop = Shop(_route(fc.Approval(rules={"no-free-items": "price below 1.00, hold delivery"})), block_size=1)
    shop.run()
    shop.change(1001, "110.00")
    shop.change(1002, "0.00")
    result = shop.run()
    assert _sent(result) == []
    assert _waits(result) == [
        ("1001", "upsert", "a change matches the rule no-free-items"),
        ("1002", "upsert", "price is 0.00, below 1.00"),
    ]


def test_a_rule_that_holds_a_group_holds_the_others_of_it_too() -> None:
    approval = fc.Approval(group="department", rules={"no-free-items": "price below 1.00, hold group"})
    items = _item(1001, department="dairy"), _item(1002, "0.00", department="dairy"), _item(1003, department="bakery")
    result = Shop(_route(approval), *items).run()
    assert _sent(result) == [("upsert", "1003")]
    assert _waits(result) == [
        ("1001", "upsert", "its group waits, by the rule no-free-items"),
        ("1002", "upsert", "price is 0.00, below 1.00"),
    ]


# -- a route that replaces slices --------------------------------------------------------------------


class Slices(MemoryDestination):
    """Tills that replace a store's prices whole; the test's flow has one store."""

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        self.records.clear()
        return super().write(ctx, block)


def _replacing(approval: fc.Approval | None = None) -> fc.Route:
    return fc.Route(Slices("tills"), write_mode="replace_slice", approval=approval)


def test_a_replaced_slice_waits_whole_for_the_records_it_would_lose() -> None:
    shop = _full_shop(_replacing())
    for item in range(1002, 1012):
        shop.source.delete(str(item))
    shop.change(1001, "110.00")
    result = shop.run()
    assert (_sent(result), len(shop.tills.records)) == ([], 20)
    assert (result.deliveries("tills")[-1].state, result.deliveries("tills")[-1].reason) == (
        "held",
        "would delete 10 of 20 records",
    )
    by_op = [each.op for each in result.holds("tills")]
    assert (by_op.count("upsert"), by_op.count("delete")) == (10, 10)
    lost = [each for each in result.holds("tills") if each.op == "delete"]
    assert (lost[0].key, lost[0].reason, lost[0].current) == ("1002", "would delete 10 of 20 records", _item(1002))


def test_a_replaced_slice_counts_against_what_its_last_replacement_sent() -> None:
    shop = _full_shop(_replacing())
    for first in (1001, 1010):  # nine and nine: neither is a mass delete, though the 18 together would be
        for item in range(first, first + 9):
            shop.source.delete(str(item))
        assert shop.run().holds("tills") == []
    assert len(shop.tills.records) == 2


def test_one_match_holds_a_replaced_slice() -> None:
    shop = Shop(_replacing(MOVES))
    shop.run()
    shop.change(1001, "200.00")
    result = shop.run()
    assert _waits(result) == [
        ("1001", "upsert", "price moves from 100.00 to 200.00, more than 30%"),
        ("1002", "upsert", "a change matches the rule price-moves"),
    ]


# -- what the destination has now --------------------------------------------------------------------


class Readable(MemoryDestination):
    """Tills whose prices can be read, as changed by hand; the first `failures` reads fail."""

    def __init__(self, name: str, failures: int = 0) -> None:
        super().__init__(name)
        self.failures = failures

    def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
        if self.failures:
            self.failures -= 1
            raise fc.Retry(timedelta(minutes=5), "the tills are closed") if self.failures else OSError("no answer")
        return {each.change_id: self.records.get(each.change_id) for each in changes}


def test_a_change_is_compared_with_what_the_destination_has_now() -> None:
    shop = Shop(_route(MOVES, Readable("tills")))
    shop.run()
    shop.tills.records["1001#0"] = _item(1001, "190.00")
    shop.tills.records["1002#0"] = _item(1002, "10.00")
    shop.change(1001, "200.00")
    shop.change(1002, "100.00")
    result = shop.run()
    assert _sent(result) == [("upsert", "1001")]
    assert _waits(result) == [("1002", "upsert", "price moves from 10.00 to 100.00, more than 30%")]
    assert result.holds("tills")[0].current_is == "read"


def test_a_destination_that_cannot_be_read_is_asked_again_and_nothing_is_sent_meanwhile() -> None:
    shop = Shop(_route(MOVES, Readable("tills", failures=2)))
    result = shop.run()
    assert _sent(result) == [("upsert", "1001"), ("upsert", "1002")]
    assert shop.engine.clock.waited == timedelta(minutes=5 + 2)


def test_a_destination_that_can_never_be_read_fails_the_delivery() -> None:
    result = Shop(_route(MOVES, Readable("tills", failures=99))).run()
    delivery = result.deliveries("tills")[0]
    assert (delivery.state, delivery.reason) == ("failed", "gave up after 6 tries: the tills are closed")


def test_what_waits_shows_the_destinations_value_whatever_held_it() -> None:
    tills = Readable("tills")
    shop = Shop(_route(fc.Approval(mode="every-record"), tills), _item(1001))
    tills.records["1001#0"] = _item(1001, "90.00")
    [hold] = shop.run().holds("tills")
    assert (hold.current, hold.current_is) == (_item(1001, "90.00"), "read")


def test_what_waits_shows_the_last_value_sent_when_the_read_fails() -> None:
    tills = Readable("tills", failures=1)
    [hold] = Shop(_route(fc.Approval(mode="every-record"), tills), _item(1001)).run().holds("tills")
    assert (hold.current, hold.current_is) == (None, "last sent")


def test_a_destination_that_does_not_say_what_it_has_is_told_by_the_last_value_sent() -> None:
    class SaysNothing(MemoryDestination):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            return {}

    shop = Shop(_route(MOVES, SaysNothing("tills")))
    shop.run()
    shop.change(1001, "200.00")
    assert shop.run().holds("tills")[0].current_is == "last sent"


# -- errors ------------------------------------------------------------------------------------------


def test_a_precondition_that_raises_fails_the_delivery_and_nothing_of_the_block_is_sent() -> None:
    shop = Shop()

    @shop.flow.route("tills").needs_approval
    def clearance_items(change: fc.Change) -> bool:
        return bool((change.record or {})["clearance"])

    result = shop.run()
    delivery = result.deliveries("tills")[0]
    assert (delivery.state, "KeyError: 'clearance'" in (delivery.reason or "")) == ("failed", True)
    assert _sent(result) == []


# -- what follows a waiting change waits behind it ----------------------------------------------------


def test_a_later_change_of_a_waiting_record_waits_behind_it_and_others_go() -> None:
    shop = Shop(_route(MOVES))
    shop.run()
    shop.change(1001, "200.00")
    shop.run()
    shop.change(1001, "120.00")
    shop.change(1002, "110.00")
    result = shop.run()
    assert _sent(result) == [("upsert", "1002")]
    [hold] = result.holds("tills")
    assert (hold.reason, hold.behind) == ("price moves from 100.00 to 200.00, more than 30%", 1)
    shop.change(1001, "121.00")
    assert shop.run().holds("tills")[0].behind == 2


def test_a_later_change_of_a_waiting_group_waits_behind_it() -> None:
    items = _item(1001, department="dairy"), _item(1002, department="dairy"), _item(1003, department="bakery")
    approval = fc.Approval(group="department", rules={"price-moves": "price moves over 30%, hold group"})
    shop = Shop(_route(approval), *items)
    shop.run()
    shop.change(1001, "200.00", department="dairy")
    shop.run()
    shop.change(1002, "110.00", department="dairy")
    shop.change(1003, "110.00", department="bakery")
    result = shop.run()
    assert _sent(result) == [("upsert", "1003")]
    assert [(each.key, each.behind) for each in result.holds("tills")] == [("1001", 1)]


def test_a_change_that_waits_behind_another_is_no_part_of_a_later_mass_delete() -> None:
    approval = fc.Approval(rules={"price-moves": "price moves over 30%"})
    shop = _full_shop(_route(approval))
    shop.change(1001, "200.00")
    shop.run()
    for item in range(1001, 1011):  # ten, of which one waits behind its own change
        shop.source.delete(str(item))
    result = shop.run()
    assert (len(_sent(result)), [(each.key, each.behind) for each in result.holds("tills")]) == (9, [("1001", 1)])


def test_a_split_record_waits_in_the_pieces_that_match() -> None:
    shop = Shop(_route(fc.Approval(rules={"no-free-items": "price below 1.00"})), _item(1001))

    @shop.flow.route("tills").transform
    def per_size(change: fc.Change, ctx: fc.Context) -> object:
        record = change.record or {}
        return [replace(change, record={**record, "price": price}) for price in (Decimal("0.00"), Decimal("5.00"))]

    result = shop.run()
    assert [each.change_id for each in result.received("tills")] == ["1001#1"]
    assert [each.change_id for each in result.holds("tills")] == ["1001#0"]


@pytest.mark.parametrize("mode", ["never", "watch"])
def test_a_required_rule_holds_in_every_mode(mode: str) -> None:
    rules = {"no-free-items": fc.Rule("price below 1.00", required=True)}
    approval = fc.Approval(mode="never" if mode == "never" else "watch", rules=rules)
    result = Shop(_route(approval), _item(1001, "0.00"), _item(1002)).run()
    assert (_sent(result), len(result.holds("tills"))) == ([("upsert", "1002")], 1)
