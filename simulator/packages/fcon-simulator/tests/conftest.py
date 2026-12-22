"""The simulator's inner tests' fixtures: the shop system (shop_system.py), serving deletions, its state and a clock."""

import json
from pathlib import Path

import pytest
from shop_system import ORDERS, PRODUCTS, STARTING_SET, Clock, shop_routes

from fcon_simulator.kit import SimulatedSystem, SystemState


@pytest.fixture
def starting_set(tmp_path: Path) -> Path:
    path = tmp_path / "starting_set.json"
    path.write_text(json.dumps(STARTING_SET), encoding="utf-8")
    return path


@pytest.fixture
def shop(starting_set: Path) -> SimulatedSystem:
    return SimulatedSystem(
        name="shop",
        title="Shop",
        serves=(PRODUCTS,),
        receives=(ORDERS,),
        routes=shop_routes,
        starting_set=starting_set,
        serves_deletions=True,  # its reads of changes report deletions, so the state keeps them
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def state(shop: SimulatedSystem, clock: Clock) -> SystemState:
    return SystemState(shop, seed=7, clock=clock)
