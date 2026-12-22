"""A worker running the connection tests asked for on the pages (run-actions, design decision 3).

A worker claims the oldest request for a package version it hosts, queued or with its lease run
out, across tenants; runs the connector's test as the person who asked, the outcome recorded as
the connection's last test (a test that cannot run is a failed outcome, never a crash); and marks
the request done. Each test records a package of its own, its dataset `prices` reading through
"erp-prices" with a test that accepts one key, and `notes` through "erp-notes" with no test.
"""

import logging
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from connections_kit import KEY_TEXT, REASON

from fcon_server.connections.changing import Target, set_secret
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.viewing import LastTest, show_connection
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant
from fcon_server.worker.connection_tests import claim_test, run_test_request
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.supervisor import WorkerSettings, run_worker

pytestmark = pytest.mark.database

CACHE = Path(tempfile.mkdtemp(prefix="fcon-test-environments-"))  # never the user's own cache, which a worker cleans
KEY = EncryptionKey(KEY_TEXT)
ACCEPTED = "k3y-0f-the-trial"
WORKER = Context(request_tenant(), "system:worker", "worker-test")
WITHIN_S = 30

PACKAGE = """
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource


class ErpSettings(fc.Settings):
    api_key: fc.Secret = fc.Secret("erp-api-key")


class Prices(MemorySource):
    connection = "erp-prices"
    settings = ErpSettings

    def test(self, ctx):
        if ctx.settings.api_key.reveal() != %(accepted)r:
            raise fc.Fail("the ERP refused the key")


class Notes(MemorySource):
    connection = "erp-notes"


prices = fc.Dataset("prices", source=Prices([], key="id"), key="id", change=fc.Full())
notes = fc.Dataset("notes", source=Notes([], key="id"), key="id", change=fc.Full())
"""


@dataclass(frozen=True)
class Request:
    state: str
    row_version: int


@pytest.fixture
def code(record_package: Callable[[str], HostedCode]) -> HostedCode:
    return record_package(PACKAGE % {"accepted": ACCEPTED})


def worker_of(tenant: Context) -> Context:
    """A worker of the tenant: it claims the tenant's requests only."""
    return replace(WORKER, tenant_id=tenant.tenant_id)


def operator(tenant: Context) -> Caller:
    return Caller(replace(tenant, reason=REASON), Role.OPERATOR)


def queue(store: Store, tenant: Context, connection: str, hosted: Hosted) -> UUID:
    """A request of the tenant's operator to test `connection` with the hosted package version."""
    with store.transaction(tenant) as tx:
        key = tx.insert(
            CONNECTION_TEST_REQUEST,
            {"connection": connection, "package": hosted.package, "version": hosted.version, "state": "queued"},
        )
    return UUID(str(key["id"]))


def request(store: Store, tenant: Context, request_id: UUID) -> Request:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Request,
            "SELECT state, row_version FROM fcon.connection_test_request WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": request_id},
        )
    assert found is not None
    return found


def last_test(store: Store, tenant: Context, connection: str) -> LastTest | None:
    return show_connection(store, operator(tenant), connection).last_test


# -- claiming --------------------------------------------------------------------------------


def test_a_worker_claims_a_request_for_a_version_it_hosts(store: Store, tenant: Context, code: HostedCode):
    request_id = queue(store, tenant, "erp-prices", code.hosted)

    claimed = claim_test(store, worker_of(tenant), (code.hosted,))

    assert claimed is not None and (claimed.tenant_id, claimed.id) == (tenant.tenant_id, request_id)
    assert (claimed.connection, claimed.created_by) == ("erp-prices", tenant.actor)
    assert request(store, tenant, request_id).state == "claimed"


def test_a_worker_leaves_a_request_for_a_version_it_does_not_host(store: Store, tenant: Context, code: HostedCode):
    request_id = queue(store, tenant, "erp-prices", code.hosted)

    assert claim_test(store, worker_of(tenant), (Hosted(code.hosted.package, "9.9"),)) is None
    assert request(store, tenant, request_id).state == "queued"


def test_a_worker_leaves_another_tenants_request_for_a_version_of_the_same_name(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], code: HostedCode
):
    """package-switch, design decision 2: two tenants may hold the same package and number with other code."""
    other = new_tenant()
    request_id = queue(store, other, "erp-prices", code.hosted)

    assert claim_test(store, worker_of(tenant), (code.hosted,)) is None
    assert request(store, other, request_id).state == "queued"


def test_a_worker_hosting_nothing_claims_no_request(store: Store):
    assert claim_test(store, WORKER, ()) is None


def test_a_request_claimed_by_a_worker_whose_lease_ran_out_is_claimed_again(
    store: Store, tenant: Context, code: HostedCode, force_test_request: Callable[..., None]
):
    request_id = queue(store, tenant, "erp-prices", code.hosted)
    claim_test(store, worker_of(tenant), (code.hosted,))
    force_test_request(tenant, request_id, lease_ends_at=datetime.now(UTC) - timedelta(seconds=1))

    claimed = claim_test(store, worker_of(tenant), (code.hosted,))

    assert claimed is not None and claimed.id == request_id


def test_a_request_claimed_by_a_worker_still_in_its_lease_is_left(store: Store, tenant: Context, code: HostedCode):
    queue(store, tenant, "erp-prices", code.hosted)
    claim_test(store, worker_of(tenant), (code.hosted,))

    assert claim_test(store, worker_of(tenant), (code.hosted,)) is None


class Down:
    """A database out of reach."""

    def connection(self) -> AbstractContextManager[psycopg.Connection[tuple[object, ...]]]:
        """Refuses to lend a connection."""
        raise psycopg.OperationalError("the database is down")


def test_a_claim_that_fails_is_logged_and_tried_again_later(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="fcon.worker")

    assert claim_test(Store(Down(), SystemClock(), new_id), WORKER, (Hosted("shop", "1.0"),)) is None

    assert "a test's claim failed" in caplog.text


# -- running --------------------------------------------------------------------------------


def test_a_claimed_request_s_outcome_is_the_last_test_by_who_asked(store: Store, tenant: Context, code: HostedCode):
    set_secret(store, operator(tenant), Target("erp-prices", "erp-api-key"), ACCEPTED, key=KEY)
    request_id = queue(store, tenant, "erp-prices", code.hosted)
    claimed = claim_test(store, worker_of(tenant), (code.hosted,))
    assert claimed is not None

    run_test_request(store, WORKER, claimed, code, KEY)

    last = last_test(store, tenant, "erp-prices")
    assert last is not None and (last.is_ok, last.tested_by) == (True, tenant.actor)
    assert request(store, tenant, request_id).state == "done"


def test_a_test_that_cannot_run_is_a_failed_outcome(store: Store, tenant: Context, code: HostedCode):
    request_id = queue(store, tenant, "erp-notes", code.hosted)
    claimed = claim_test(store, worker_of(tenant), (code.hosted,))
    assert claimed is not None

    run_test_request(store, WORKER, claimed, code, KEY)

    last = last_test(store, tenant, "erp-notes")
    assert last is not None and last.reason == (
        "no connector of the package that uses erp-notes has a test: give its source or destination a test method"
    )
    assert request(store, tenant, request_id).state == "done"


def test_a_request_claimed_again_meanwhile_is_left_to_its_new_worker(
    store: Store, tenant: Context, code: HostedCode, caplog: pytest.LogCaptureFixture
):
    request_id = queue(store, tenant, "erp-notes", code.hosted)
    claimed = claim_test(store, worker_of(tenant), (code.hosted,))
    assert claimed is not None
    stale = replace(claimed, row_version=claimed.row_version - 1)
    caplog.set_level(logging.WARNING, logger="fcon.worker")

    run_test_request(store, WORKER, stale, code, KEY)

    assert request(store, tenant, request_id).state == "claimed"
    assert "given up" in caplog.text


@pytest.mark.usefixtures("empty_queue")  # the worker claims other tenants' tasks too
def test_a_running_worker_runs_a_queued_request(store: Store, tenant: Context, code: HostedCode):
    set_secret(store, operator(tenant), Target("erp-prices", "erp-api-key"), ACCEPTED, key=KEY)
    request_id = queue(store, tenant, "erp-prices", code.hosted)
    stop = threading.Event()
    settings = WorkerSettings(beat_every_s=0.05, encryption_key=KEY, cache=CACHE)
    worker = threading.Thread(target=run_worker, args=(store, worker_of(tenant), (code,), stop, settings))
    worker.start()
    try:
        deadline = time.monotonic() + WITHIN_S
        while request(store, tenant, request_id).state != "done" and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        worker.join(WITHIN_S)

    last = last_test(store, tenant, "erp-prices")
    assert last is not None and last.is_ok
