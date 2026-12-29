"""Fixtures of ERP 1's inner tests: its state on a clock a test moves, and a program calling it."""

import pytest
from erp_calls import Program
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.erp import system
from fcon_simulator.kit import SystemState


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def state(clock: Clock) -> SystemState:
    return SystemState(system(), clock=clock)


@pytest.fixture
def program(state: SystemState) -> Program:
    return Program(TestClient(state.system.app(state)))


@pytest.fixture
def signed_in(program: Program) -> Program:
    program.sign_in()
    return program
