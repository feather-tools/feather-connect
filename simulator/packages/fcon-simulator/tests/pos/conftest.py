"""Fixtures of POS 1's inner tests: its state on a clock a test moves, and a program calling it."""

import pytest
from fastapi.testclient import TestClient
from pos_calls import Program
from shop_system import Clock

from fcon_simulator.kit import SystemState
from fcon_simulator.pos import system


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def pos(clock: Clock) -> SystemState:
    return SystemState(system(), clock=clock)


@pytest.fixture
def program(pos: SystemState) -> Program:
    return Program(TestClient(pos.system.app(pos)))


@pytest.fixture
def signed_in(program: Program) -> Program:
    program.sign_in()
    return program
