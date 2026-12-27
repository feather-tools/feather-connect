"""Tests of automatic mode (fcon_simulator.automatic, R13.9, design decisions 3 and 5).

Rounds of adds, changes and deletes in the mix set, repeated from a seed, and the timer that makes
them at the interval.
"""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest
from shop_system import PRODUCTS, START

from fcon_simulator import state as state_module
from fcon_simulator.automatic import AutomaticTimers, make_round
from fcon_simulator.kit import Change, EntryKind, Field, Making, Refusal, SimulatedSystem, SystemState
from fcon_simulator.state import Mix, Setting

WAIT_S = 5.0


def codes(state: SystemState) -> list[str]:
    return [str(entry["code"]) for entry in state.entries("products")]


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT_S):
        while not condition():
            await asyncio.sleep(0.01)


def test_a_round_adds_as_many_entries_as_the_mix_says(state: SystemState):
    state.set_mode("automatic", Mix(adds=3, changes=0, deletes=0))

    make_round(state)

    assert codes(state) == ["P-1", "P-2", "products-00001", "products-00002", "products-00003"]


def test_a_round_changes_as_many_entries_as_the_mix_says(state: SystemState):
    before = state.entries("products")
    state.set_mode("automatic", Mix(adds=0, changes=1, deletes=0))

    make_round(state)

    after = state.entries("products")
    assert [entry["code"] for entry in after] == ["P-1", "P-2"]
    assert sum(1 for old, new in zip(before, after, strict=True) if old != new) == 1


def test_a_round_deletes_as_many_entries_as_the_mix_says(state: SystemState):
    state.set_mode("automatic", Mix(adds=0, changes=0, deletes=1))

    make_round(state)

    assert len(codes(state)) == 1


def test_a_round_on_an_empty_kind_changes_and_deletes_nothing(shop: SimulatedSystem):
    state = SystemState(replace(shop, starting_set=None))
    state.set_mode("automatic", Mix(adds=0, changes=2, deletes=2))

    make_round(state)

    assert codes(state) == []


def test_the_same_seed_makes_the_same_rounds(state: SystemState):
    state.set_mode("automatic", Mix(adds=2, changes=2, deletes=1))
    for _ in range(3):
        make_round(state)
    first = state.entries("products")
    state.reset()
    state.set_mode("automatic", Mix(adds=2, changes=2, deletes=1))
    for _ in range(3):
        make_round(state)

    assert state.entries("products") == first


def test_automatic_mode_stops_adding_when_a_kind_is_full(state: SystemState, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(state_module, "MAX_ENTRIES", 3)
    state.set_mode("automatic", Mix(adds=5, changes=0, deletes=0))

    make_round(state)

    assert len(codes(state)) == 3


def test_an_entry_made_with_a_key_already_taken_is_left_out(shop: SimulatedSystem):
    state = SystemState(shop)
    state.add("products", {"code": "products-00001", "name": "Taken", "price": "1"})
    state.set_mode("automatic", Mix(adds=2, changes=0, deletes=0))

    make_round(state)

    assert codes(state) == ["P-1", "P-2", "products-00001", "products-00002"]


def test_a_burst_of_events_makes_many_changes_in_a_round(state: SystemState):
    state.burst_size = 20
    state.set_mode("automatic", Mix(adds=0, changes=0, deletes=0))
    state.set_scenario("burst-of-events", Setting(on=True))
    changed: list[str] = []
    state.change_listeners.append(lambda change: changed.append(change.key))

    make_round(state)

    assert len(changed) == 20


def test_keys_rewritten_gives_a_changed_entry_a_new_key(state: SystemState):
    state.set_mode("automatic", Mix(adds=0, changes=1, deletes=0))
    state.set_scenario("keys-rewritten", Setting(on=True))

    make_round(state)

    assert len(codes(state)) == 2
    assert set(codes(state)) != {"P-1", "P-2"}


def test_keys_rewritten_leaves_an_entry_as_it_is_when_its_new_key_is_taken(state: SystemState):
    state.add("products", {"code": "products-00001", "name": "Taken", "price": "1"})  # the key the round makes
    before = state.entries("products")
    state.set_mode("automatic", Mix(adds=0, changes=1, deletes=0))
    state.set_scenario("keys-rewritten", Setting(on=True))

    make_round(state)

    assert state.entries("products") == before


def test_a_kind_with_only_its_key_has_nothing_to_change(shop: SimulatedSystem):
    codes_only = EntryKind(name="codes", label="Codes", key="code", fields=(Field("code", "Code"),))
    state = SystemState(replace(shop, serves=(codes_only,), starting_set=None))
    state.add("codes", {"code": "C-1"})
    state.set_mode("automatic", Mix(adds=0, changes=1, deletes=0))

    make_round(state)

    assert state.entries("codes") == [{"code": "C-1"}]


def test_a_round_applies_the_mix_to_every_kind_served(shop: SimulatedSystem):
    other = replace(PRODUCTS, name="parts", label="Parts")
    state = SystemState(replace(shop, serves=(PRODUCTS, other), starting_set=None))
    state.set_mode("automatic", Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    assert (len(state.entries("products")), len(state.entries("parts"))) == (1, 1)


def test_a_round_adds_to_a_kind_keyed_by_a_whole_number(shop: SimulatedSystem):
    numbered = EntryKind(
        name="orders", label="Orders", key="number", fields=(Field("number", "Number", kind="integer"),)
    )
    state = SystemState(replace(shop, serves=(numbered,), receives=(), starting_set=None))
    state.set_mode("automatic", Mix(adds=2, changes=0, deletes=0))

    make_round(state)

    assert state.entries("orders") == [{"number": 1}, {"number": 2}]


def test_a_started_timer_makes_rounds_at_the_interval(state: SystemState):
    state.set_mode("automatic", Mix(interval_seconds=0.1, adds=1, changes=0, deletes=0))

    async def run() -> None:
        timers = AutomaticTimers()
        timers.start(state)
        await wait_until(lambda: len(codes(state)) >= 4)
        await timers.stop_all()

    asyncio.run(run())


def test_a_timer_whose_round_fails_says_so_and_keeps_running(shop: SimulatedSystem, caplog: pytest.LogCaptureFixture):
    first_refused = EntryKind(
        name="things", label="Things", key="code", fields=(Field("code", "Code"),),
        maker=lambda rng, number: {"code": "" if number == 1 else f"T-{number}"},
    )  # fmt: skip
    state = SystemState(replace(shop, serves=(first_refused,), starting_set=None))
    state.set_mode("automatic", Mix(interval_seconds=0.1, adds=1, changes=0, deletes=0))

    async def run() -> None:
        timers = AutomaticTimers()
        timers.start(state)
        await wait_until(lambda: state.keys("things") == ["T-2"])
        await timers.stop_all()

    asyncio.run(run())

    assert [record.getMessage() for record in caplog.records] == [
        "simulator shop: a round of automatic mode failed: Code must not be empty."
    ]


def test_a_stopped_timer_makes_no_more_rounds(state: SystemState):
    state.set_mode("automatic", Mix(interval_seconds=0.1, adds=1, changes=0, deletes=0))

    async def run() -> list[str]:
        timers = AutomaticTimers()
        timers.start(state)
        timers.start(state)  # started again: still one timer
        await wait_until(lambda: len(codes(state)) >= 3)
        timers.stop(state.system.name)
        timers.stop(state.system.name)  # stopped again: nothing to stop
        stopped_at = codes(state)
        await asyncio.sleep(0.3)  # three intervals: no round may come
        return stopped_at

    stopped_at = asyncio.run(run())

    assert codes(state) == stopped_at


def test_a_round_goes_on_when_a_change_listener_fails(state: SystemState):
    def failing(_change: Change) -> None:
        raise RuntimeError("the webhook is down")

    state.change_listeners.append(failing)
    state.set_mode("automatic", Mix(adds=3, changes=0, deletes=0))

    make_round(state)

    assert codes(state) == ["P-1", "P-2", "products-00001", "products-00002", "products-00003"]


# -- a maker that sees its system (issue 132) --------------------------------------


def price_for_a_product_held(rng: object, number: int, making: Making) -> dict[str, object]:
    """A price made for the first product held, valid from the system's today: a maker that takes `making`.

    Refused while no product is held, as ERP 1's maker of prices is.
    """
    if not making.held["products"]:
        raise Refusal("A price needs a product.")
    return {"code": f"PR-{number}", "product": making.held["products"][0], "valid_from": making.today.isoformat()}


PRICES = EntryKind(
    name="prices",
    label="Prices",
    key="code",
    fields=(Field("code", "Code"), Field("product", "Product"), Field("valid_from", "Valid from", kind="date")),
    seeing_maker=price_for_a_product_held,
)


def test_a_maker_that_takes_a_third_argument_sees_today_and_the_keys_held(shop: SimulatedSystem):
    state = SystemState(replace(shop, serves=(PRODUCTS, PRICES)), clock=lambda: START + timedelta(days=3))
    state.set_mode("automatic", Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    assert state.entries("prices") == [{"code": "PR-2", "product": "P-1", "valid_from": "2027-02-03"}]


def test_a_maker_that_takes_two_arguments_still_makes_entries(shop: SimulatedSystem):
    plain = EntryKind(
        name="things", label="Things", key="code", fields=(Field("code", "Code"),),
        maker=lambda rng, number: {"code": f"T-{number}"},
    )  # fmt: skip
    state = SystemState(replace(shop, serves=(plain,), starting_set=None))
    state.set_mode("automatic", Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    assert state.keys("things") == ["T-1"]


# -- a maker that refuses for want of another kind's entries (design decision 4 of simulator-fixes) ---


def prices_with_no_product(shop: SimulatedSystem, mix: Mix) -> SystemState:
    """A state serving prices, then products, holding two prices and no product, in automatic mode with `mix`."""
    state = SystemState(replace(shop, serves=(PRICES, PRODUCTS), starting_set=None), clock=lambda: START)
    for code in ("PR-A", "PR-B"):
        state.add("prices", {"code": code, "product": "P-1", "valid_from": "2027-01-31"})
    state.set_mode("automatic", mix)
    return state


def test_a_kind_whose_maker_refuses_gets_no_new_entry_in_the_round(shop: SimulatedSystem):
    state = prices_with_no_product(shop, Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    assert state.keys("prices") == ["PR-A", "PR-B"]


def test_a_kind_whose_maker_refuses_gets_no_changed_entry_in_the_round(shop: SimulatedSystem):
    state = prices_with_no_product(shop, Mix(adds=0, changes=1, deletes=0))
    before = state.entries("prices")

    make_round(state)

    assert state.entries("prices") == before


def test_a_kind_whose_maker_refuses_still_has_entries_deleted_in_the_round(shop: SimulatedSystem):
    state = prices_with_no_product(shop, Mix(adds=1, changes=1, deletes=1))

    make_round(state)

    assert len(state.keys("prices")) == 1


def test_the_other_kinds_go_on_when_a_maker_refuses(shop: SimulatedSystem):
    state = prices_with_no_product(shop, Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    assert state.keys("products") == ["products-00002"]
