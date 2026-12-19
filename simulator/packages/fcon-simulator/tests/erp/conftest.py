"""The ERP simulator's inner tests' fixtures: the system with a clock a test moves, its state, a client.

A test that pushes to the hub gives `erp_system` a fake sender (test_webhook.py); the rest run
with no hub address.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.erp import erp_system
from fcon_simulator.kit import SimulatedSystem, SystemState


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def erp() -> SimulatedSystem:
    return erp_system({})


@pytest.fixture
def state(erp: SimulatedSystem, clock: Clock) -> SystemState:
    return SystemState(erp, clock=clock)


@pytest.fixture
def client(state: SystemState) -> Iterator[TestClient]:
    with TestClient(state.system.app(state)) as client:
        yield client
