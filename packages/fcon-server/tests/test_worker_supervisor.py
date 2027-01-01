"""The worker's supervisor running (engine-workers, design decisions 3 and 6): its row, its heartbeat, its clean stop.

Each test runs the supervisor on a thread of its own, with a heartbeat every 50 ms, and asks it
to stop through the event a stop signal sets.
"""

import logging
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from install_kit import a_stored_version, requests_of

from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.registry.switching import list_packages, switch
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context, bound
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker import supervisor
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.listing import ListedWorker, list_workers
from fcon_server.worker.reads import READ_OVER_TIME
from fcon_server.worker.supervisor import WorkerSettings, run_worker

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDERS_1 = HostedCode(Hosted("orders", "1.0"), Path("src"), "orders")  # its code never runs: no task is queued
CACHE = Path(tempfile.mkdtemp(prefix="fcon-test-environments-"))  # never the user's own cache, which a worker cleans
QUICK = WorkerSettings(beat_every_s=0.05, refresh_every_s=0.05, cache=CACHE)
WITHIN_S = 10


DATASETS = """
import time

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource


class Slow(MemorySource):
    # A source that takes a while over each block.

    def read(self, ctx, pos, partition=None):
        for block in super().read(ctx, pos, partition):
            time.sleep(0.5)
            yield block


orders = fc.Dataset("orders", source=MemorySource([{"id": 1}, {"id": 2}], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
slow = fc.Dataset("slow", source=Slow([{"id": 1}, {"id": 2}], key="id", block_size=1), key="id", change=fc.Full())
slow_flow = fc.Flow("slow-copy", slow, to=[MemoryDestination("slow-copy-destination")])
class Hung(MemorySource):
    # A source that never gives a block.

    def read(self, ctx, pos, partition=None):
        while True:
            time.sleep(1)
        yield from ()


hung = fc.Dataset("hung", source=Hung([], key="id"), key="id", change=fc.Full())
hung_flow = fc.Flow("hung-copy", hung, to=[MemoryDestination("hung-copy-destination")])
slower = fc.Dataset("slower", source=Slow([{"id": 1}, {"id": 2}], key="id", block_size=1), key="id", change=fc.Full())
slower_flow = fc.Flow("slower-copy", slower, to=[MemoryDestination("slower-copy-destination")])


class Stuck(MemoryDestination):
    # A destination that never answers a block.

    def write(self, ctx, block):
        while True:
            time.sleep(1)


stuck = fc.Dataset("stuck", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
stuck_flow = fc.Flow("stuck-copy", stuck, to=[Stuck("stuck-copy-destination")])


class Shop(fc.Source):
    # The shop, pushing its orders as events.
    pass


pushed = fc.Dataset("pushed", source=Shop(), key="id", change=fc.Events())
pushed_flow = fc.Flow("pushed-copy", pushed, to=[MemoryDestination("pushed-copy-destination")])


class SlowShop(fc.Source):
    # The shop's system, taking two seconds over each fetch.

    def fetch(self, ctx, keys):
        time.sleep(2)
        yield fc.Block([{"id": int(key)} for key in keys], last=True)


fetched = fc.Dataset("fetched", source=SlowShop(), key="id", change=fc.Events())
fetched_flow = fc.Flow("fetched-copy", fetched, to=[MemoryDestination("fetched-copy-destination")])
"""


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class State:
    state: str


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_STATE = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def queue_read(store: Store, tenant: Context, package: str, dataset: str = "orders") -> UUID:
    """A run of the dataset's flow, started, with a read of the whole dataset on version 1.0 queued; the read's id."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}-copy"})
        dataset_entry = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
        assert flow is not None and dataset_entry is not None
        partition = ensure_partition(tx, dataset_entry.id, parse_scheme(""), {})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        task_id = add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
    assert task_id is not None
    return task_id


def task_state(store: Store, tenant: Context, task_id: UUID) -> str:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(State, _STATE, {"id": task_id})
    assert found is not None
    return found.state


@dataclass
class Running:
    stop: threading.Event
    thread: threading.Thread

    def stopped(self) -> None:
        self.stop.set()
        self.thread.join(WITHIN_S)


@contextmanager
def worker_running(
    store: Store, tenant: Context, *code: HostedCode, settings: WorkerSettings = QUICK
) -> Generator[None]:
    """A worker hosting `code`, run on a thread of its own while the block runs, then asked to stop."""
    stop = threading.Event()
    thread = threading.Thread(target=run_worker, args=(store, tenant, code, stop, settings))
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(WITHIN_S)


def listed(store: Store, tenant: Context) -> tuple[ListedWorker, ...]:
    return list_workers(store, Caller(tenant, Role.VIEWER)).workers


def wait_for(found: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + WITHIN_S
    while not found() and time.monotonic() < deadline:
        time.sleep(0.02)
    return found()


@pytest.fixture
def running(store: Store, tenant: Context) -> Iterator[Running]:
    stop = threading.Event()
    thread = threading.Thread(target=run_worker, args=(store, tenant, (ORDERS_1,), stop, QUICK))
    thread.start()
    worker = Running(stop, thread)
    yield worker
    worker.stopped()


def test_a_running_worker_is_listed_with_what_it_hosts(store: Store, tenant: Context, running: Running):
    assert wait_for(lambda: [each.hosts for each in listed(store, tenant)] == [(ORDERS_1.hosted,)])


def test_a_running_worker_beats_while_it_runs(
    store: Store, tenant: Context, running: Running, force_worker: Callable[..., None]
):
    assert wait_for(lambda: len(listed(store, tenant)) == 1)
    [worker] = listed(store, tenant)
    force_worker(tenant, worker.id, last_heard_at=datetime.now(UTC) - timedelta(minutes=1))

    assert wait_for(lambda: not listed(store, tenant)[0].is_gone)


def test_a_worker_asked_to_stop_is_no_longer_listed(store: Store, tenant: Context, running: Running):
    assert wait_for(lambda: len(listed(store, tenant)) == 1)

    running.stopped()

    assert listed(store, tenant) == ()


def test_a_starting_worker_removes_workers_silent_for_a_week(
    store: Store, tenant: Context, running: Running, force_worker: Callable[..., None]
):
    assert wait_for(lambda: len(listed(store, tenant)) == 1)
    [old] = listed(store, tenant)
    running.stopped()
    force_worker(tenant, old.id, last_heard_at=datetime.now(UTC) - timedelta(days=8))

    with worker_running(store, tenant, ORDERS_1):
        assert wait_for(lambda: len(listed(store, tenant)) == 1)
        assert listed(store, tenant)[0].id != old.id
        assert old.id not in worker_ids(store, tenant)


def worker_ids(store: Store, tenant: Context) -> list[UUID]:
    with store.transaction(tenant) as tx:
        return [row.id for row in tx.fetch_all(WorkerId, "SELECT id FROM fcon.worker WHERE tenant_id = %(tenant_id)s")]


@dataclass(frozen=True)
class WorkerId:
    id: UUID


class Flaky:
    """The session's connections, but the next `failures` attempts to connect fail, as with the database down."""

    def __init__(self, source: ConnectionSource) -> None:
        self.source = source
        self.failures = 0

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        if self.failures:
            self.failures -= 1
            raise psycopg.OperationalError("the database is down")
        with self.source.connection() as connection:
            yield connection


def test_a_heartbeat_that_fails_is_tried_again_at_the_next_beat(
    store: Store, store_source: ConnectionSource, tenant: Context, force_worker: Callable[..., None]
):
    flaky = Flaky(store_source)
    stop = threading.Event()
    worker = threading.Thread(
        target=run_worker,
        args=(Store(flaky, SystemClock(), new_id), tenant, (ORDERS_1,), stop, QUICK),
    )
    worker.start()
    try:
        assert wait_for(lambda: len(listed(store, tenant)) == 1)
        flaky.failures = 1
        assert wait_for(lambda: flaky.failures == 0)
        [listed_worker] = listed(store, tenant)
        force_worker(tenant, listed_worker.id, last_heard_at=datetime.now(UTC) - timedelta(minutes=1))

        assert wait_for(lambda: not listed(store, tenant)[0].is_gone)
    finally:
        stop.set()
        worker.join(WITHIN_S)


def test_a_worker_runs_a_read_of_a_version_it_hosts_to_its_end(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    read = queue_read(store, tenant, code.hosted.package)

    with worker_running(store, tenant, code):
        assert wait_for(lambda: task_state(store, tenant, read) == "done")


def test_a_task_whose_store_fails_is_tried_again_spending_no_try_and_the_worker_goes_on(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode], monkeypatch: pytest.MonkeyPatch
):
    code = record_package(DATASETS)
    read = queue_read(store, tenant, code.hosted.package)

    def raising(*_args: object) -> None:
        raise StoreError("the database went away")

    monkeypatch.setattr(supervisor, "run_read", raising)
    with worker_running(store, tenant, code):
        assert wait_for(lambda: attempts_of(store, tenant, read) == ["retried: the database went away"])


def test_a_task_whose_store_still_fails_as_it_ends_is_given_up_and_the_worker_goes_on(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    code = record_package(DATASETS)
    queue_read(store, tenant, code.hosted.package)

    def raising(*_args: object) -> None:
        raise StoreError("the database went away")

    monkeypatch.setattr(supervisor, "run_read", raising)
    monkeypatch.setattr(supervisor, "retry_database_error", raising)
    caplog.set_level(logging.WARNING, logger="fcon.worker")
    with worker_running(store, tenant, code):
        assert wait_for(lambda: "given up: the database went away; then the database went away" in caplog.text)


def test_a_plan_whose_store_fails_is_tried_again_spending_no_try(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode], monkeypatch: pytest.MonkeyPatch
):
    code = record_package(DATASETS)
    _, plan_id = queue_run(store, tenant, code.hosted.package)

    def raising(*_args: object) -> None:
        raise StoreError("the database went away")

    monkeypatch.setattr(supervisor, "run_plan", raising)
    with worker_running(store, tenant):
        assert wait_for(lambda: attempts_of(store, tenant, plan_id) == ["retried: the database went away"])


def queue_run(store: Store, tenant: Context, package: str, dataset: str = "orders") -> tuple[UUID, UUID]:
    """A run of the dataset's flow, queued, with its plan task on version 1.0; the run's and the plan's ids."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}-copy"})
        assert flow is not None
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        plan_id = add_task(tx, NewTask("plan", flow.id, "1.0", run_id=run_id))
    assert plan_id is not None
    return run_id, plan_id


def run_state(store: Store, tenant: Context, run_id: UUID) -> str:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            State, "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": run_id}
        )
    assert found is not None
    return found.state


def tasks_of_run(store: Store, tenant: Context, run_id: UUID) -> list[str]:
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            KindState,
            "SELECT kind, state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s"
            " AND kind <> 'deliver' ORDER BY kind",
            {"run_id": run_id},
        )
    return [f"{each.kind} {each.state}" for each in found]


_DELIVERIES = """
    SELECT delivery.state FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE delivery.tenant_id = %(tenant_id)s AND route.tenant_id = %(tenant_id)s AND route.name = %(name)s
"""
_DELIVERY_ATTEMPTS = """
    SELECT attempt.state, attempt.error_message FROM fcon.delivery_attempt AS attempt
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = attempt.tenant_id AND delivery.id = attempt.delivery_id
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE attempt.tenant_id = %(tenant_id)s AND delivery.tenant_id = %(tenant_id)s AND route.tenant_id = %(tenant_id)s
        AND route.name = %(name)s
    ORDER BY attempt.number
"""


def deliveries_of(store: Store, tenant: Context, route: str) -> list[str]:
    """The states of the deliveries of the route, by its full name."""
    with store.transaction(tenant) as tx:
        return [each.state for each in tx.fetch_all(State, _DELIVERIES, {"name": route})]


@dataclass(frozen=True)
class DeliveryAttempt:
    state: str
    error_message: str | None


def delivery_attempts_of(store: Store, tenant: Context, route: str) -> list[str]:
    """The route's delivery attempts, as "state: error"."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_all(DeliveryAttempt, _DELIVERY_ATTEMPTS, {"name": route})
    return [f"{each.state}: {each.error_message}" for each in found]


def test_a_worker_delivers_what_a_run_sealed(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    queue_run(store, tenant, code.hosted.package)

    with worker_running(store, tenant, code):
        assert wait_for(
            lambda: deliveries_of(store, tenant, f"{code.hosted.package}.orders-copy-destination") == ["applied"]
        )


def test_a_delivery_past_its_time_limit_is_stopped_to_be_tried_again(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    queue_run(store, tenant, code.hosted.package, "stuck")
    route = f"{code.hosted.package}.stuck-copy-destination"

    with worker_running(store, tenant, code, settings=replace(QUICK, deliver_time_limit_s=1.0)):
        assert wait_for(lambda: delivery_attempts_of(store, tenant, route) == ["retried: over its time limit"])


@dataclass(frozen=True)
class KindState:
    kind: str
    state: str


def test_a_worker_runs_a_run_from_its_plan_to_its_seal(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    run_id, _ = queue_run(store, tenant, code.hosted.package)

    with worker_running(store, tenant, code):
        assert wait_for(lambda: run_state(store, tenant, run_id) == "succeeded")

    assert tasks_of_run(store, tenant, run_id) == ["plan done", "read done", "seal done"]


def test_a_worker_hosting_no_package_still_plans_a_run(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    run_id, _ = queue_run(store, tenant, code.hosted.package)

    with worker_running(store, tenant):
        assert wait_for(lambda: tasks_of_run(store, tenant, run_id) == ["plan done", "read queued", "seal queued"])


def test_a_plan_whose_store_fails_is_given_up_and_the_worker_goes_on(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    code = record_package(DATASETS)
    _, plan_id = queue_run(store, tenant, code.hosted.package)

    def raising(*_args: object) -> None:
        raise LeaseLostError

    monkeypatch.setattr(supervisor, "run_plan", raising)
    caplog.set_level(logging.WARNING, logger="fcon.worker")
    with worker_running(store, tenant):
        assert wait_for(lambda: f"task {plan_id}: given up: the task's lease was lost" in caplog.text)


def test_a_worker_hosting_no_package_beats_and_claims_no_read(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    read = queue_read(store, tenant, code.hosted.package)

    with worker_running(store, tenant):
        assert wait_for(lambda: [each.hosts for each in listed(store, tenant)] == [()])
        time.sleep(0.3)  # a few claim rounds
        assert task_state(store, tenant, read) == "queued"


def test_a_worker_running_its_tasks_at_once_claims_no_more(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    reads = [queue_read(store, tenant, code.hosted.package, dataset) for dataset in ("slow", "slower")]

    def states() -> list[str]:
        return sorted(task_state(store, tenant, each) for each in reads)

    with worker_running(store, tenant, code, settings=replace(QUICK, tasks_at_once=1)):
        assert wait_for(lambda: states() == ["claimed", "queued"])
        time.sleep(0.5)  # the first read is still at its blocks, a second apart
        assert states() == ["claimed", "queued"]
        assert wait_for(lambda: states() == ["done", "done"])


def test_scheduled_reads_leave_a_workers_last_place_to_an_events_work(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode], force_task: Callable[..., None]
):
    """The reads hang, as an hour of comparison would, so the last place is all there is for the event's."""
    code = record_package(DATASETS)
    hung = queue_read(store, tenant, code.hosted.package, "hung")
    scheduled = queue_read(store, tenant, code.hosted.package)
    settings = replace(QUICK, tasks_at_once=2, read_time_limit_s=10.0)  # outlasts the event's read when busy

    with worker_running(store, tenant, code, settings=settings):
        assert wait_for(lambda: task_state(store, tenant, hung) == "claimed")
        time.sleep(0.3)  # a few claim rounds
        assert task_state(store, tenant, scheduled) == "queued"

        force_task(tenant, scheduled, trigger="event")

        assert wait_for(lambda: task_state(store, tenant, scheduled) == "done")
        assert task_state(store, tenant, hung) == "claimed"


def test_a_claim_that_fails_is_tried_again(
    store_source: ConnectionSource, tenant: Context, caplog: pytest.LogCaptureFixture
):
    flaky = Flaky(store_source)
    caplog.set_level(logging.WARNING, logger="fcon.worker")

    with worker_running(Store(flaky, SystemClock(), new_id), tenant, ORDERS_1):
        # The install's and the connection test's claims come first, and the heartbeat and the versions
        # thread may take some of them too: enough that the task's claim fails as well.
        flaky.failures = 8
        assert wait_for(lambda: "a claim failed, tried again" in caplog.text)
        assert wait_for(lambda: flaky.failures == 0)  # the database is back before the worker stops


def test_a_task_whose_claim_is_lost_mid_read_is_given_up_without_a_write(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    force_task: Callable[..., None],
    caplog: pytest.LogCaptureFixture,
):
    code = record_package(DATASETS)
    read = queue_read(store, tenant, code.hosted.package, "slow")
    caplog.set_level(logging.WARNING, logger="fcon.worker")

    with worker_running(store, tenant, code):
        assert wait_for(lambda: task_state(store, tenant, read) == "claimed")
        force_task(tenant, read, claim_token=new_id())  # another worker claimed it since
        assert wait_for(lambda: f"task {read}: given up" in caplog.text)

    assert task_state(store, tenant, read) == "claimed"


PID_DATASETS = """
import os
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource


class Noting(MemorySource):
    # A source that notes the id of the process reading it.

    def read(self, ctx, pos, partition=None):
        with Path(%(pids)r).open("a", encoding="utf-8") as pids:
            pids.write(str(os.getpid()) + " ")
        yield from super().read(ctx, pos, partition)


orders = fc.Dataset("orders", source=Noting([{"id": 1}], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
returns = fc.Dataset("returns", source=Noting([{"id": 1}], key="id"), key="id", change=fc.Full())
returns_flow = fc.Flow("returns-copy", returns, to=[MemoryDestination("returns-copy-destination")])
"""


def test_the_next_task_of_a_version_takes_its_warm_host(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path
):
    pids = tmp_path / "pids.txt"
    code = record_package(PID_DATASETS % {"pids": str(pids)})
    first = queue_read(store, tenant, code.hosted.package, "orders")

    with worker_running(store, tenant, code, settings=replace(QUICK, tasks_at_once=1)):
        assert wait_for(lambda: task_state(store, tenant, first) == "done")
        second = queue_read(store, tenant, code.hosted.package, "returns")
        assert wait_for(lambda: task_state(store, tenant, second) == "done")

    first_pid, second_pid = pids.read_text(encoding="utf-8").split()
    assert second_pid == first_pid


def test_a_read_past_its_time_limit_is_stopped_to_be_tried_again(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    read = queue_read(store, tenant, code.hosted.package, "hung")

    with worker_running(store, tenant, code, settings=replace(QUICK, read_time_limit_s=1.0)):
        assert wait_for(lambda: task_state(store, tenant, read) == "queued" and bool(attempts_of(store, tenant, read)))

    assert attempts_of(store, tenant, read) == [f"retried: {READ_OVER_TIME}"]


@dataclass(frozen=True)
class Attempt:
    outcome: str
    error_message: str | None


def attempts_of(store: Store, tenant: Context, task_id: UUID) -> list[str]:
    with store.transaction(tenant) as tx:
        attempts = tx.fetch_all(
            Attempt,
            "SELECT outcome, error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s"
            " AND task_id = %(id)s ORDER BY attempt",
            {"id": task_id},
        )
    return [f"{each.outcome}: {each.error_message}" for each in attempts]


def test_a_worker_asked_to_stop_mid_read_lets_the_read_end_and_claims_no_more(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode]
):
    code = record_package(DATASETS)
    first = queue_read(store, tenant, code.hosted.package, "slow")
    stop = threading.Event()
    worker = threading.Thread(target=run_worker, args=(store, tenant, (code,), stop, replace(QUICK, tasks_at_once=1)))
    worker.start()
    assert wait_for(lambda: task_state(store, tenant, first) == "claimed")
    second = queue_read(store, tenant, code.hosted.package, "slower")

    stop.set()
    worker.join(WITHIN_S)

    assert not worker.is_alive()
    assert (task_state(store, tenant, first), task_state(store, tenant, second)) == ("done", "queued")
    assert listed(store, tenant) == ()


def pushed_to(
    store: Store,
    tenant: Context,
    set_setting: Callable[[Context, UUID, str, str], None],
    package: str,
    dataset: str,
    event: Event,
) -> UUID:
    """Pushes the event to the package's dataset, its flow switched on; the seal task's id."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}-copy"})
    assert flow is not None
    set_setting(tenant, flow.id, "on", "on")
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, f"{package}.{dataset}"), [event])
        seal = tx.fetch_one(Id, "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal'")
    assert seal is not None
    return seal.id


def test_a_worker_seals_a_pushed_slices_events_in_a_host_of_its_version(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: Callable[[Context, UUID, str, str], None],
):
    code = record_package(DATASETS)
    seal = pushed_to(store, tenant, set_setting, code.hosted.package, "pushed", Event("evt-1", record={"id": 1}))

    with worker_running(store, tenant, code):
        assert wait_for(lambda: task_state(store, tenant, seal) == "done")


def test_a_fetch_within_its_own_time_limit_outlasts_the_seal_time_limit(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: Callable[[Context, UUID, str, str], None],
):
    code = record_package(DATASETS)
    seal = pushed_to(store, tenant, set_setting, code.hosted.package, "fetched", Event("evt-1", key="1"))

    with worker_running(store, tenant, code, settings=replace(QUICK, seal_time_limit_s=1.0)):
        assert wait_for(lambda: task_state(store, tenant, seal) == "done")

    with store.transaction(tenant) as tx:
        found = tx.fetch_one(State, "SELECT state FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s")
    assert found == State("done")


def test_a_task_runs_bound_to_its_tenant_for_the_log(store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch):
    now = datetime.now(UTC)
    claimed = ClaimedTask(
        tenant.tenant_id, new_id(), "plan", None, new_id(), "1.0.0", None, None, new_id(), 1, 0, now, now
    )
    seen: list[str | None] = []

    def watched(*_args: object) -> None:
        context = bound()
        seen.append(None if context is None else context.tenant_id)

    monkeypatch.setattr(supervisor, "_run_supervised", watched)
    worker = replace(tenant, tenant_id="the-workers")  # a worker's own context, across tenants

    supervisor._run_task(store, worker, claimed, None, WorkerSettings())  # pyright: ignore[reportPrivateUsage, reportArgumentType]  # no host needed

    assert seen == [tenant.tenant_id]


# Installs (package-install, design decisions 2 and 8).


def test_a_worker_hosting_nothing_answers_an_install_of_any_version(store: Store, tenant: Context, tmp_path: Path):
    version_id = a_stored_version(store, tenant, tmp_path)
    install(store, Caller(replace(tenant, actor="user:7"), Role.OPERATOR), InstallAsked("shop-flows", "1.3"))

    with worker_running(store, tenant):
        assert wait_for(lambda: [each.state for each in requests_of(store, tenant, version_id)] == ["answered"])

    assert finish_install(store, tenant, requests_of(store, tenant, version_id)[0].id)


def test_a_starting_worker_removes_an_environment_installed_nowhere(store: Store, tenant: Context, tmp_path: Path):
    cache = tmp_path / "cache"
    (cache / ("e" * 64) / "site").mkdir(parents=True)

    with worker_running(store, tenant, settings=replace(QUICK, cache=cache)):
        assert wait_for(lambda: not (cache / ("e" * 64)).exists())


# Hosting installed versions and switching (package-switch, design decisions 2 and 3).


def test_a_worker_starts_a_switchs_target_takes_it_live_and_reports_it_hosted(
    store: Store, tenant: Context, tmp_path: Path
):
    version_id = a_stored_version(store, tenant, tmp_path)
    operator = Caller(replace(tenant, actor="user:7"), Role.OPERATOR)
    install(store, operator, InstallAsked("shop-flows", "1.3"))

    with worker_running(store, tenant, settings=replace(QUICK, cache=tmp_path / "cache")):
        assert wait_for(lambda: [each.state for each in requests_of(store, tenant, version_id)] == ["answered"])
        assert finish_install(store, tenant, requests_of(store, tenant, version_id)[0].id)
        switch(store, operator, "shop-flows", "1.3")

        assert wait_for(lambda: list_packages(store, operator)[0].live == "1.3")
        assert wait_for(lambda: [each.hosts for each in listed(store, tenant)] == [(Hosted("shop-flows", "1.3"),)])


def test_a_cache_that_cannot_be_cleaned_is_logged_and_the_worker_goes_on(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
):
    def refused(*_arguments: object) -> int:
        raise PermissionError("the folder is in use")

    monkeypatch.setattr(supervisor, "clean_cache", refused)

    supervisor._clean_cache(store, tenant, tmp_path)  # pyright: ignore[reportPrivateUsage]  # it runs once an hour

    assert "the environments' cache was not cleaned, tried again in an hour: the folder is in use" in caplog.text
