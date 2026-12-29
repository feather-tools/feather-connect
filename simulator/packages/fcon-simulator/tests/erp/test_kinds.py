"""Tests of ERP 1's kinds of entry as automatic mode makes them (task 3.2)."""

from fcon_simulator.automatic import make_round
from fcon_simulator.kit import SystemState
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


def test_automatic_mode_goes_on_with_no_material_to_price(state: SystemState):
    for kind in ("materials", "prices"):
        for key in state.keys(kind):
            state.delete(kind, key)
    state.set_mode("automatic", Mix(adds=1, changes=1))

    make_round(state)

    assert len(state.keys("materials")) == 1
    assert state.keys("prices") == [state.keys("materials")[0]]
