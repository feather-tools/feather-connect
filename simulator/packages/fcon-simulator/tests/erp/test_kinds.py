"""Tests of ERP 1's kinds of entry as automatic mode makes them (task 3.2)."""

import random
from datetime import date

import pytest

from fcon_simulator.automatic import make_round
from fcon_simulator.erp.kinds import PRICES
from fcon_simulator.kit import Making, Refusal, SystemState
from fcon_simulator.state import Mix


def test_automatic_mode_numbers_a_new_material_after_those_held(state: SystemState):
    state.set_mode("automatic", Mix(adds=1, changes=0))

    make_round(state)

    assert "FG-1004" in state.keys("materials")


def test_automatic_mode_prices_a_material_held(state: SystemState):
    for material in state.keys("prices"):
        state.delete("prices", material)
    state.set_mode("automatic", Mix(adds=1, changes=0))

    make_round(state)

    (price,) = state.entries("prices")
    assert price["material"] in state.keys("materials")
    assert price["currency"] == "INR"


def test_automatic_mode_makes_a_material_then_its_price_from_none(state: SystemState):
    for kind in ("materials", "prices"):
        for key in state.keys(kind):
            state.delete(kind, key)
    state.set_mode("automatic", Mix(adds=1, changes=1))

    make_round(state)

    assert len(state.keys("materials")) == 1
    assert state.keys("prices") == [state.keys("materials")[0]]


def test_a_price_is_not_made_while_no_material_is_held():
    with pytest.raises(Refusal, match="no material"):
        PRICES.make(random.Random(1), 1, (), Making(date(2027, 1, 31), {"materials": (), "prices": ()}))


def test_a_made_price_is_for_a_material_without_one():
    held = Making(date(2027, 1, 31), {"materials": ("FG-1001", "FG-1002", "FG-1003"), "prices": ("FG-1001", "FG-1003")})

    priced = {PRICES.make(random.Random(seed), 1, (), held)["material"] for seed in range(20)}

    assert priced == {"FG-1002"}


def test_a_made_price_is_for_any_material_when_every_one_has_a_price():
    held = Making(date(2027, 1, 31), {"materials": ("FG-1001", "FG-1002"), "prices": ("FG-1001", "FG-1002")})

    priced = {PRICES.make(random.Random(seed), 1, (), held)["material"] for seed in range(20)}

    assert priced == {"FG-1001", "FG-1002"}
