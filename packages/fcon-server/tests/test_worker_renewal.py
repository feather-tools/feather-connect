"""A running task's lease renewal (engine-workers, design decision 3).

The task's thread renews its lease every `renew_every`, on a thread of its own, keeping the time
of the last good renewal by `time.monotonic()`. A renewal that fails is tried again at the next
tick; once the last good one is older than the lease less one renewal, told by a watchdog of its
own even while a renewal hangs, or the claim is someone else's, it gives the task up: it says so and calls its `give_up` (the supervisor kills the host).
These tests renew every 50 ms on a lease of 300 ms; every test starts with no other tenant's task
queued (`empty_queue`).
"""

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.worker.renewal import Renewal

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

QUICK = replace(default_settings(), lease=timedelta(milliseconds=300), renew_every=timedelta(milliseconds=50))
WITHIN_S = 5


@dataclass(frozen=True)
class Lease:
    lease_ends_at: datetime


def claimed_task(store: Store, tenant: Context, flow_id: UUID, partition_id: UUID) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow_id, "1.0", run_id=run_id, partition_id=partition_id))
        claimed = claim(tx, QUICK)
    assert claimed is not None
    return claimed


def lease_ends_at(store: Store, tenant: Context, task_id: UUID) -> datetime:
    with store.transaction(tenant) as tx:
        lease = tx.fetch_one(
            Lease,
            "SELECT lease_ends_at FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert lease is not None
    return lease.lease_ends_at


def test_a_running_tasks_lease_is_renewed(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()

    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()
    time.sleep(0.5)  # longer than the lease: only renewals keep it
    renewal.finish()

    assert lease_ends_at(store, tenant, claimed.id) > claimed.lease_ends_at + timedelta(milliseconds=300)
    assert not gave_up.is_set()


def test_a_task_whose_claim_is_someone_elses_is_given_up(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: Callable[..., None],
):
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()
    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()

    force_task(tenant, claimed.id, claim_token=new_id())  # another worker claimed it since

    assert gave_up.wait(WITHIN_S)
    time.sleep(0.4)  # the watchdog sees it too, and gives it up no second time
    renewal.finish()


class Down:
    """The session's connections, unless the database is `down`: then each attempt to connect fails."""

    def __init__(self, source: ConnectionSource) -> None:
        self.source = source
        self.down = False

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        if self.down:
            raise psycopg.OperationalError("the database is down")
        with self.source.connection() as connection:
            yield connection


def test_a_task_whose_renewals_fail_for_the_lease_less_one_renewal_is_given_up(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    database = Down(store_source)
    store = Store(database, SystemClock(), new_id)
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()
    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()

    database.down = True
    started = time.monotonic()

    assert gave_up.wait(WITHIN_S)
    assert time.monotonic() - started >= 0.2  # 300 ms of lease less one renewal of 50 ms, from the last good one
    renewal.finish()


def test_a_renewal_that_fails_is_tried_again_at_the_next_tick(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    database = Down(store_source)
    store = Store(database, SystemClock(), new_id)
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()
    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()

    database.down = True
    time.sleep(0.1)  # a renewal or two fail
    database.down = False
    time.sleep(0.4)
    renewal.finish()

    assert not gave_up.is_set()
    assert lease_ends_at(store, tenant, claimed.id) > claimed.lease_ends_at + timedelta(milliseconds=300)


class Silent:
    """The session's connections, unless the database is `silent`: then a call waits until the test ends it."""

    def __init__(self, source: ConnectionSource) -> None:
        self.source = source
        self.silent = False
        self.answer = threading.Event()

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        if self.silent:
            self.answer.wait()
            raise psycopg.OperationalError("the line went silent")
        with self.source.connection() as connection:
            yield connection


def test_a_task_whose_renewal_never_comes_back_is_given_up_by_the_workers_own_clock(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    database = Silent(store_source)
    store = Store(database, SystemClock(), new_id)
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()
    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()
    assert 0 < renewal.send_within() <= 0.275  # the lease less half a renewal

    database.silent = True

    assert gave_up.wait(WITHIN_S)
    assert renewal.send_within() == 0
    renewal.finish()  # the hung renewal is left behind, not waited for
    database.answer.set()


def test_a_silence_shorter_than_half_the_lease_after_a_renewal_gives_nothing_up(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    database = Silent(store_source)
    store = Store(database, SystemClock(), new_id)
    claimed = claimed_task(store, tenant, flow_id, new_partition(tenant))
    gave_up = threading.Event()
    renewal = Renewal(store, tenant, claimed, QUICK, gave_up.set)
    renewal.start()

    database.silent = True
    time.sleep(0.15)  # one renewal's turn comes and hangs: far under the lease
    database.silent = False
    database.answer.set()

    assert not gave_up.wait(0.4)
    renewal.finish()
