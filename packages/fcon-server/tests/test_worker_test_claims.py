"""A worker's claim of a connection test is of its own tenant only (run-actions, design decision 3; package-switch, decision 2).

Two tenants may hold the same package and number with other code, so a worker running tenant B's
test with tenant A's code would run A's code with B's secrets: the claim is given the worker's
tenant, as the engine's task claim is. A connection that records what the claim runs stands in for
the database: no database.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any, cast

import psycopg

from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.worker.connection_tests import claim_test
from fcon_server.worker.heartbeats import Hosted


class Recording:
    """A connection and its cursor in one: records each statement's values and gives no row back."""

    def __init__(self) -> None:
        self.values: list[dict[str, object]] = []

    @contextmanager
    def transaction(self) -> Generator[None]:
        """A transaction that does nothing."""
        yield

    def cursor(self, row_factory: object = None) -> Recording:
        """Itself, whatever its rows would be made into."""
        del row_factory
        return self

    def execute(self, query: object, params: dict[str, object]) -> None:
        """Records the statement's values."""
        del query
        self.values.append(params)

    def fetchall(self) -> list[object]:
        """No row."""
        return []


class Lending:
    """A connection source lending the recording connection."""

    def __init__(self, recording: Recording) -> None:
        self.recording = recording

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[Any]]:
        """Lends the recording connection."""
        yield cast(psycopg.Connection[Any], self.recording)


def test_a_worker_claims_only_requests_of_its_own_tenant():
    recording = Recording()
    worker = Context(tenant_id="tenant-a", actor="system:worker", request_id="worker-test")

    assert claim_test(Store(Lending(recording), SystemClock(), new_id), worker, (Hosted("shop", "1.0"),)) is None

    assert [each["hosted_tenant"] for each in recording.values] == ["tenant-a"]
