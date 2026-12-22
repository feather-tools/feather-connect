"""When a hosted read started, as its seal task keeps it (events-and-readiness, design decision 6; review D14).

A read task's read is sealed by the run's seal task in another process, which knows the read's
start only from the read task's done attempt. Each test records a package of its own, runs a
changes-only read under a read task's id, ends it done, and runs the seal task; every test
starts with no other tenant's task queued (`empty_queue`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

import pytest

from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.engine.attempts import finish
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.worker.definitions import dataset_of, partition_of
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.seals import run_seal

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([], key="id"), key="id", change=fc.Cursor("updated_at"))
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class LastRead:
    last_read_at: datetime | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_PROGRESS = "SELECT last_read_at FROM fcon.dataset_progress WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s"


@pytest.fixture
def timed_store(store_source: ConnectionSource) -> Store:
    """The store with a clock at tomorrow 06:00 (UTC), after any claim's database time: a version opens after it."""
    return Store(
        store_source, FixedClock(datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(6), UTC)), new_id
    )


@pytest.fixture
def package(record_package: Callable[[str], HostedCode]) -> str:
    return record_package(DATASETS).hosted.package


def read_then_sealed(store: Store, tenant: Context, package: str, *records: dict[str, object]) -> tuple[UUID, datetime]:
    """Runs a changes-only read of `records` under a read task, ends it done, and seals it; gives the dataset and the read's claim time."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.orders-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.orders"})
        assert flow is not None and dataset is not None
        partition = ensure_partition(tx, dataset.id, parse_scheme(""), {})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        add_task(tx, NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        read = claim(tx, default_settings())
        assert read is not None
        found = partition_of(tx, read)
    written = start_read(store, tenant, dataset_of(found.dataset_id, found.definition, found.package_version_id),
                         read_id=read.id)  # fmt: skip
    written.add(list(records))
    with store.transaction(tenant) as tx:
        finish(tx, read)
        seal: ClaimedTask | None = claim(tx, default_settings())
    assert seal is not None
    run_seal(store, tenant, RunningTask(seal, default_settings()), 600.0)
    return dataset.id, read.claimed_at


def last_read_at(store: Store, tenant: Context, dataset_id: UUID) -> datetime | None:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(LastRead, _PROGRESS, {"id": dataset_id})
    return None if found is None else found.last_read_at


def test_a_hosted_read_that_found_nothing_keeps_when_its_attempt_started(
    timed_store: Store, tenant: Context, package: str
):
    dataset_id, claimed_at = read_then_sealed(timed_store, tenant, package)

    assert last_read_at(timed_store, tenant, dataset_id) == claimed_at


def test_a_hosted_read_is_dated_by_its_attempts_start_not_its_first_block(
    timed_store: Store, tenant: Context, package: str
):
    dataset_id, claimed_at = read_then_sealed(timed_store, tenant, package, {"id": 1})

    assert last_read_at(timed_store, tenant, dataset_id) == claimed_at


_SLICE = "SELECT last_read_at FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s"


def test_a_hosted_read_that_found_nothing_keeps_when_its_attempt_started_on_its_tasks_slice(
    timed_store: Store, tenant: Context, package: str
):
    dataset_id, claimed_at = read_then_sealed(timed_store, tenant, package)

    with timed_store.transaction(tenant) as tx:
        found = tx.fetch_all(LastRead, _SLICE, {"id": dataset_id})
    assert found == [LastRead(claimed_at)]


def test_a_hosted_read_that_found_nothing_never_moves_its_slices_last_read_back(
    timed_store: Store, tenant: Context, package: str
):
    # A later read of the slice sealed first; this read started before it (adversarial A17).
    dataset_id, claimed_at = read_then_sealed(timed_store, tenant, package)
    later = claimed_at + timedelta(days=1)
    with timed_store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.partition SET last_read_at = %(at)s WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"at": later, "id": dataset_id},
        )

    read_then_sealed(timed_store, tenant, package)

    with timed_store.transaction(tenant) as tx:
        found = tx.fetch_all(LastRead, _SLICE, {"id": dataset_id})
    assert found == [LastRead(later)]
