"""A seal task run by a worker (engine-tasks, decision 4): its run's done reads sealed and the task ended together.

The seal reads only the store, so it runs with no host. Each test records a package of its own,
starts a run of its flow with a read task, writes that read under the task's id and ends it
done, then claims the run's seal task; every test starts with no other tenant's task queued
(`empty_queue`).
"""

import logging
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import LiteralString
from uuid import UUID

import psycopg
import pytest

from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.sealing import lock_partitions
from fcon_server.data.versions import EmptySliceError
from fcon_server.engine.attempts import finish
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import OPERATOR_SETTING
from fcon_server.store.transaction import Store
from fcon_server.worker import seals
from fcon_server.worker.definitions import dataset_of, partition_of
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.seals import run_seal

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])


class Listing(MemorySource):  # pushed records whose source can also list them all
    def list_all(self, ctx):
        yield fc.Block(list(self.records.values()), last=True)


listed = fc.Dataset("listed", source=Listing([], key="id"), key="id", change=fc.Events(), partition=fc.ByKeyHash(1))
listed_flow = fc.Flow("listed-copy", listed, to=[MemoryDestination("listed-copy-destination")], schedule="0 2 * * *")


class Fetching(Listing):  # and fetches a record by its key
    def fetch(self, ctx, keys):
        yield fc.Block([self.records[key] for key in keys if key in self.records], last=True)


fetching = fc.Dataset("fetching", source=Fetching([], key="id"), key="id", change=fc.Events(), partition=fc.ByKeyHash(1))
fetching_flow = fc.Flow(
    "fetching-copy", fetching, to=[MemoryDestination("fetching-copy-destination")], schedule="0 2 * * *"
)
polled = fc.Dataset("polled", source=Fetching([], key="id"), key="id", change=fc.Cursor("at"), compare=fc.Compare("0 2 * * *"))
polled_flow = fc.Flow("polled-copy", polled, to=[MemoryDestination("polled-copy-destination")])
"""

TIME_LIMIT_S = 600.0


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class State:
    state: str


@dataclass(frozen=True)
class Attempt:
    outcome: str
    error_message: str | None


@dataclass(frozen=True)
class Sealing:
    """A run whose read is done, and its seal task, claimed."""

    seal: ClaimedTask
    read_id: UUID
    partition_id: UUID


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_TASK = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_RUN = "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_VERSIONS = "SELECT state FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s"
_ATTEMPTS = """
    SELECT outcome, error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
    ORDER BY attempt
"""


@pytest.fixture
def package(record_package: Callable[[str], HostedCode]) -> str:
    """A package of a name of its own, its code written from `DATASETS`, recorded at version 1.0."""
    return record_package(DATASETS).hosted.package


def sealing(store: Store, tenant: Context, package: str, *records: dict[str, object]) -> Sealing:
    """A run of the orders flow with a read and a seal task; the read of `records` done, kept under its task's id; its seal task claimed."""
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
        read = claim(tx, default_settings())  # the seal waits for the read (its barrier)
        assert read is not None
        found = partition_of(tx, read)
    written = start_read(
        store,
        tenant,
        dataset_of(found.dataset_id, found.definition, found.package_version_id),
        [{}],
        read_id=read.id,
    )
    written.add(list(records))
    with store.transaction(tenant) as tx:
        finish(tx, read)
        seal = claim(tx, default_settings())
    assert seal is not None
    return Sealing(seal, read.id, partition.id)


def sealed(store: Store, tenant: Context, claimed: ClaimedTask, time_limit_s: float = TIME_LIMIT_S) -> None:
    run_seal(store, tenant, RunningTask(claimed, default_settings()), time_limit_s)


def state(store: Store, tenant: Context, query: LiteralString, row_id: UUID | None) -> list[str]:
    with store.transaction(tenant) as tx:
        return [row.state for row in tx.fetch_all(State, query, {"id": row_id})]


def attempts_of(store: Store, tenant: Context, claimed: ClaimedTask) -> list[Attempt]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})


def test_a_seal_seals_its_runs_done_read_and_ends_done(store: Store, tenant: Context, package: str):
    work = sealing(store, tenant, package, {"id": 1}, {"id": 2})

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _VERSIONS, work.read_id) == ["sealed"]
    assert state(store, tenant, _TASK, work.seal.id) == ["done"]
    assert state(store, tenant, _RUN, work.seal.run_id) == ["succeeded"]


def test_a_seal_whose_lease_was_lost_rolls_its_seal_back(
    store: Store, tenant: Context, package: str, force_task: Callable[..., None]
):
    work = sealing(store, tenant, package, {"id": 1})
    force_task(tenant, work.seal.id, claim_token=new_id())  # another worker claimed it since

    with pytest.raises(LeaseLostError):
        sealed(store, tenant, work.seal)

    assert state(store, tenant, _VERSIONS, work.read_id) == ["open"]


def test_an_empty_read_is_cleaned_up_and_fails_the_seal_and_its_run(store: Store, tenant: Context, package: str):
    work = sealing(store, tenant, package)  # the source held no orders; the dataset may not be empty

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _VERSIONS, work.read_id) == ["cleaned_up"]
    assert attempts_of(store, tenant, work.seal) == [
        Attempt("failed", f'the read of {package}.orders returned no records for the slice "All" and would empty it')
    ]
    assert state(store, tenant, _RUN, work.seal.run_id) == ["failed"]


def test_a_read_whose_keys_other_stores_hold_fails_the_seal_saying_so(
    store: Store, tenant: Context, package: str, monkeypatch: pytest.MonkeyPatch
):
    work = sealing(store, tenant, package)

    def all_held_elsewhere(*_: object) -> None:
        raise EmptySliceError("Store store-02", held_elsewhere=True)

    monkeypatch.setattr(seals, "_seal", all_held_elsewhere)  # a table's read, as the seal finds it
    sealed(store, tenant, work.seal)

    assert attempts_of(store, tenant, work.seal) == [
        Attempt(
            "failed",
            f'the read of {package}.orders kept no records for the slice "Store store-02": every key it read is'
            " another store's, and it would empty the slice",
        )
    ]


@contextmanager
def slice_being_sealed(store: Store, tenant: Context, partition_id: UUID) -> Generator[None]:
    """Another transaction holding the slice's sealing lock while the block runs."""
    locked = threading.Event()
    done = threading.Event()

    def hold() -> None:
        with store.transaction(tenant) as tx:
            lock_partitions(tx, [partition_id])
            locked.set()
            done.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    locked.wait(10)
    try:
        yield
    finally:
        done.set()
        holder.join(10)


def test_a_seal_over_its_time_limit_is_rolled_back_and_tried_again(store: Store, tenant: Context, package: str):
    work = sealing(store, tenant, package, {"id": 1})

    with slice_being_sealed(store, tenant, work.partition_id):  # the seal waits for its lock
        sealed(store, tenant, work.seal, time_limit_s=0.2)

    assert state(store, tenant, _VERSIONS, work.read_id) == ["open"]
    assert attempts_of(store, tenant, work.seal) == [Attempt("retried", "over its time limit")]


def test_a_seal_ending_is_logged_naming_its_tenant_task_run_and_kind(
    store: Store, tenant: Context, package: str, caplog: pytest.LogCaptureFixture
):
    work = sealing(store, tenant, package, {"id": 1})
    caplog.set_level(logging.INFO, logger="fcon.worker")

    sealed(store, tenant, work.seal)

    claimed = work.seal
    assert f"tenant {tenant.tenant_id}: seal task {claimed.id} of run {claimed.run_id} done" in caplog.messages
    assert str(claimed.claim_token) not in caplog.text


def test_a_route_naming_no_flow_in_the_catalog_fails_the_seal_saying_so(
    store: Store, tenant: Context, package: str, database_url: str
):
    work = sealing(store, tenant, package, {"id": 1})
    with psycopg.connect(database_url) as connection:  # a catalog no recording makes: the route's flow is not there
        connection.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, '{flow}', '\"nowhere\"')"
            " WHERE tenant_id = %(tenant_id)s AND name = %(name)s",
            {"tenant_id": tenant.tenant_id, "name": f"{package}.orders-copy-destination"},
        )

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _VERSIONS, work.read_id) == ["cleaned_up"]
    assert attempts_of(store, tenant, work.seal) == [
        Attempt("failed", f"the route {package}.orders-copy-destination names no flow in the catalog")
    ]


_HOSTED_SEALS = """
    SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND is_hosted AND partition_id = %(id)s
"""


def test_an_event_that_comes_while_a_comparisons_seal_waits_gets_a_seal_of_its_own(
    store: Store, tenant: Context, package: str
):
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.listed-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.listed"})
        assert flow is not None and dataset is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": flow.id, "setting": "on", "value": "on"})
        partition = ensure_partition(tx, dataset.id, parse_scheme("bucket:1"), {"bucket": 0})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=partition.id))  # the comparison's

    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, f"{package}.listed"), [Event("evt-2", record={"id": 2})])

    assert state(store, tenant, _HOSTED_SEALS, partition.id) == ["queued"]


_QUESTIONS = """
    SELECT state FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND partition_id = %(id)s AND kind = 'trigger'
"""


def overtaken_comparison(store: Store, tenant: Context, package: str, name: str) -> Sealing:
    """A comparison of dataset `name` whose read of record 1 was overtaken by a fetch sealed meanwhile; its seal claimed."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{name}-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{name}"})
        assert flow is not None and dataset is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": flow.id, "setting": "on", "value": "on"})
        partition = ensure_partition(tx, dataset.id, parse_scheme("bucket:1"), {"bucket": 0})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        add_task(tx, NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        read = claim(tx, default_settings())
        assert read is not None
        found = partition_of(tx, read)
    data = dataset_of(found.dataset_id, found.definition, found.package_version_id)
    comparison = start_read(store, tenant, data, [{"bucket": 0}], read_id=read.id, way="comparison")
    fetch = start_read(store, tenant, data, way="fetch")
    fetch.add([{"id": 1, "status": "shipped"}])
    fetch.seal()
    comparison.add([{"id": 1, "status": "paid"}])
    with store.transaction(tenant) as tx:
        finish(tx, read)
        seal = claim(tx, default_settings())
    assert seal is not None
    return Sealing(seal, read.id, partition.id)


def test_a_comparisons_seal_asks_again_for_a_record_it_was_not_sure_of(store: Store, tenant: Context, package: str):
    work = overtaken_comparison(store, tenant, package, "fetching")

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _QUESTIONS, work.partition_id) == ["waiting"]


def test_a_comparisons_seal_that_asks_again_adds_the_slices_event_seal(store: Store, tenant: Context, package: str):
    work = overtaken_comparison(store, tenant, package, "fetching")

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _HOSTED_SEALS, work.partition_id) == ["queued"]


def test_a_seal_of_a_dataset_that_cannot_fetch_asks_nothing_again(store: Store, tenant: Context, package: str):
    work = overtaken_comparison(store, tenant, package, "listed")

    sealed(store, tenant, work.seal)

    assert state(store, tenant, _QUESTIONS, work.partition_id) == []


# -- a poll that can no longer ask again: its dataset no longer takes events by key (#207, convention 19) --------


def overtaken_poll(store: Store, tenant: Context, package: str) -> Sealing:
    """A poll of "polled" overtaken by a fetch of record 1; then a deployment took its compare= away; its seal claimed."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.polled-copy"})
        dataset = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.polled"})
        assert flow is not None and dataset is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": flow.id, "setting": "on", "value": "on"})
        partition = ensure_partition(tx, dataset.id, parse_scheme(""), {})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        add_task(tx, NewTask("seal", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        read = claim(tx, default_settings())
        assert read is not None
        found = partition_of(tx, read)
    data = dataset_of(found.dataset_id, found.definition, found.package_version_id)
    poll = start_read(store, tenant, data, read_id=read.id)
    fetch = start_read(store, tenant, data, way="fetch")
    fetch.add([{"id": 1, "status": "shipped", "at": 1}])
    fetch.seal()
    poll.add([{"id": 1, "status": "paid", "at": 1}])
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition - 'event_kind' - 'compare'"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"id": dataset.id},
        )
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver'", {})
        finish(tx, read)
        seal = claim(tx, default_settings())
    assert seal is not None
    return Sealing(seal, read.id, partition.id)


def test_a_poll_that_can_no_longer_ask_again_is_not_sealed_so_its_position_stays(
    store: Store, tenant: Context, package: str
):
    """Its next poll reads the record again; sealed, the update it left out would be passed for good."""
    work = overtaken_poll(store, tenant, package)

    sealed(store, tenant, work.seal)

    assert (state(store, tenant, _TASK, work.seal.id), state(store, tenant, _VERSIONS, work.read_id)) == (
        ["failed"],
        ["cleaned_up"],
    )
