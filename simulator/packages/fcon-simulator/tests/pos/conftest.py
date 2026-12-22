"""Fixtures of POS 1's inner tests: its state on a test's clock, and a program calling it."""

import pytest
from fastapi.testclient import TestClient
from pos_calls import Clock, Program

from fcon_simulator.kit import SystemState
from fcon_simulator.pos import system


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def pos(clock: Clock) -> SystemState:
    return SystemState(system(), clock=clock)


@pytest.fixture
def client(pos: SystemState) -> TestClient:
    return TestClient(pos.system.app(pos))


@pytest.fixture
def program(client: TestClient) -> Program:
    return Program(client)


@pytest.fixture
def signed_in(program: Program) -> Program:
    program.sign_in()
    return program
