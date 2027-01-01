"""A plan task run by a worker (engine-tasks, decision 3): its run started, its read and seal added, in the supervisor.

The plan reads only the catalog, so it runs with no host. Each test records a package of its own,
queues a run of one of its flows with its plan task, and claims it; every test starts with no
other tenant's task queued (`empty_queue`).
"""

import logging
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

import pytest

from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.errors import BusyError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import OPERATOR_SETTING
from fcon_server.store.transaction import Store
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.plans import run_plan
from fcon_server.worker.reads import RunningTask

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
changes = fc.Dataset(
    "changes", source=MemorySource([{"id": 1, "at": 1}], key="id"), key="id", change=fc.Cursor("at")
)
changes_flow = fc.Flow("changes-copy", changes, to=[MemoryDestination("changes-copy-destination")])
events = fc.Dataset("events", source=MemorySource([], key="id"), key="id", change=fc.Events())
events_flow = fc.Flow("events-copy", events, to=[MemoryDestination("events-copy-destination")])
hashed = fc.Dataset(
    "hashed", source=MemorySource([], key="id"), key="id", change=fc.Full(), partition=fc.ByKeyHash(2)
)
hashed_flow = fc.Flow("hashed-copy", hashed, to=[MemoryDestination("hashed-copy-destination")])
stores = fc.Slices(
    "store",
    [fc.Slice("store-01", source=MemorySource([], key="id")), fc.Slice("store-02", source=MemorySource([], key="id"))],
)
sales = fc.Dataset("sales", source=stores, key="id", change=fc.Full())
sales_flow = fc.Flow("sales-copy", sales, to=[MemoryDestination("sales-copy-destination")])


class Listing(FetchingMemorySource):  # pushed records whose source can also list them all, and fetch one
    def list_all(self, ctx):
        yield fc.Block(list(self.records.values()), last=True)


listed = fc.Dataset("listed", source=Listing([], key="id"), key="id", change=fc.Events(), partition=fc.ByKeyHash(2))
listed_flow = fc.Flow("listed-copy", listed, to=[MemoryDestination("listed-copy-destination")], schedule="0 2 * * *")
unscheduled = fc.Dataset("unscheduled", source=Listing([], key="id"), key="id", change=fc.Events())
unscheduled_flow = fc.Flow("unscheduled-copy", unscheduled, to=[MemoryDestination("unscheduled-copy-destination")])


class OnlyListing(fc.Source):  # pushed records whose source lists them all, and can't fetch one
    def read(self, ctx, pos, partition=None):
        yield fc.Block([], last=True)

    def list_all(self, ctx):
        yield fc.Block([], last=True)


unfetched = fc.Dataset("unfetched", source=OnlyListing(), key="id", change=fc.Events())
unfetched_flow = fc.Flow(
    "unfetched-copy", unfetched, to=[MemoryDestination("unfetched-copy-destination")], schedule="0 2 * * *"
)
by_bucket = fc.Dataset(
    "by-bucket",
    source=Listing([], key="id"),
    key="id",
    change=fc.Cursor("at"),
    partition=fc.ByKeyHash(2),
    compare=fc.Compare("0 2 * * *"),
)
by_bucket_flow = fc.Flow("by-bucket-copy", by_bucket, to=[MemoryDestination("by-bucket-copy-destination")])
by_shop = fc.Dataset(
    "by-shop", source=MemorySource([], key="id"), key="id", change=fc.Cursor("at"), partition=fc.ByValue("shop")
)
by_shop_flow = fc.Flow("by-shop-copy", by_shop, to=[MemoryDestination("by-shop-copy-destination")])
unlisted = fc.Dataset(
    "unlisted",
    source=FetchingMemorySource([], key="id"),
    key="id",
    change=fc.Cursor("at"),
    compare=fc.Compare("0 2 * * *"),
)
unlisted_flow = fc.Flow("unlisted-copy", unlisted, to=[MemoryDestination("unlisted-copy-destination")])
"""

TIME_LIMIT_S = 600.0


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Task:
    kind: str
    state: str
    partition_id: UUID | None


@dataclass(frozen=True)
class State:
    state: str


@dataclass(frozen=True)
class Tries:
    state: str
    tries_spent: int


_TRIES = "SELECT state, tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class Attempt:
    outcome: str
    error_message: str | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_TASKS = """
    SELECT kind, state, partition_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s
    ORDER BY CASE kind WHEN 'plan' THEN 0 WHEN 'read' THEN 1 ELSE 2 END
"""
_RUN = "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_ATTEMPTS = """
    SELECT outcome, error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s
    ORDER BY attempt
"""


@pytest.fixture
def package(record_package: Callable[[str], HostedCode]) -> str:
    """A package of a name of its own, its code written from `DATASETS`, recorded at version 1.0."""
    return record_package(DATASETS).hosted.package


def claimed_plan(
    store: Store,
    tenant: Context,
    package: str,
    dataset: str = "orders",
    slice_: dict[str, str] | None = None,
    *,
    is_comparison: bool = False,
) -> ClaimedTask:
    """A run of the dataset's flow, of one slice or none, a comparison or not, queued, with its plan task on version 1.0, claimed (plans only)."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}-copy"})
        assert flow is not None
        run = NewRun(flow_id=flow.id, started_by="backfill", slice=slice_, is_comparison=is_comparison)
        run_id = add_run(tx, run)
        add_task(tx, NewTask("plan", flow.id, "1.0", run_id=run_id))
        claimed = claim(tx, default_settings(), kinds=["plan"])
    assert claimed is not None
    return claimed


def planned(store: Store, tenant: Context, claimed: ClaimedTask, time_limit_s: float = TIME_LIMIT_S) -> None:
    run_plan(store, tenant, RunningTask(claimed, default_settings()), time_limit_s)


def tasks_of(store: Store, tenant: Context, claimed: ClaimedTask) -> list[Task]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Task, _TASKS, {"run_id": claimed.run_id})


def run_state(store: Store, tenant: Context, claimed: ClaimedTask) -> str:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(State, _RUN, {"id": claimed.run_id})
    assert found is not None
    return found.state


def attempts_of(store: Store, tenant: Context, claimed: ClaimedTask) -> list[Attempt]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Attempt, _ATTEMPTS, {"id": claimed.id})


def the_slice_all(store: Store, tenant: Context, package: str, dataset: str) -> UUID:
    """The dataset's one slice, "All"."""
    return the_slice(store, tenant, package, dataset, "", {})


def the_slice(
    store: Store, tenant: Context, package: str, dataset: str, scheme: str, values: dict[str, object]
) -> UUID:
    """The dataset's slice of these values, under the scheme as `parse_scheme` reads it."""
    with store.transaction(tenant) as tx:
        entry = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
        assert entry is not None
        return ensure_partition(tx, entry.id, parse_scheme(scheme), values).id


@pytest.mark.parametrize("dataset", ["orders", "changes"])
def test_a_plan_adds_a_read_and_a_seal_of_the_slice_all_and_ends_done(
    store: Store, tenant: Context, package: str, dataset: str
):
    claimed = claimed_plan(store, tenant, package, dataset)

    planned(store, tenant, claimed)

    all_ = the_slice_all(store, tenant, package, dataset)
    assert tasks_of(store, tenant, claimed) == [
        Task("plan", "done", None),
        Task("read", "queued", all_),
        Task("seal", "queued", all_),
    ]


def test_a_plan_starts_its_run(store: Store, tenant: Context, package: str):
    claimed = claimed_plan(store, tenant, package)

    planned(store, tenant, claimed)

    assert run_state(store, tenant, claimed) == "running"


def test_a_plan_of_an_event_fed_dataset_adds_no_read(store: Store, tenant: Context, package: str):
    claimed = claimed_plan(store, tenant, package, "events")

    planned(store, tenant, claimed)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "done", None)]
    assert run_state(store, tenant, claimed) == "succeeded"


def test_a_plan_of_a_scheduled_pushed_dataset_whose_source_lists_all_reads_and_seals_once_through_its_whole_slice(
    store: Store, tenant: Context, package: str
):
    """One read lists every record, sorted into the buckets (ADR 0061, point 1)."""
    claimed = claimed_plan(store, tenant, package, "listed")

    planned(store, tenant, claimed)

    whole = the_slice(store, tenant, package, "listed", "bucket:2", {})
    assert tasks_of(store, tenant, claimed) == [
        Task("plan", "done", None),
        Task("read", "queued", whole),
        Task("seal", "queued", whole),
    ]


def test_a_comparisons_reads_and_seals_run_last_in_their_flow(store: Store, tenant: Context, package: str):
    compared, polled = claimed_plan(store, tenant, package, "listed"), claimed_plan(store, tenant, package)

    planned(store, tenant, compared)
    planned(store, tenant, polled)

    assert triggers_of(store, tenant, compared) == {"poll", "comparison"}  # its plan is a poll's: it reads nothing
    assert triggers_of(store, tenant, polled) == {"poll"}


@dataclass(frozen=True)
class StartedBy:
    trigger: str


def triggers_of(store: Store, tenant: Context, claimed: ClaimedTask) -> set[str]:
    """What started the tasks of the plan's run."""
    query = "SELECT trigger FROM fcon.task WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s"
    with store.transaction(tenant) as tx:
        return {each.trigger for each in tx.fetch_all(StartedBy, query, {"run_id": claimed.run_id})}


def events_waiting(store: Store, tenant: Context, package: str, *order_ids: int) -> None:
    """Events of the listed orders kept in the inbox, each waiting for its bucket's hosted seal: 1001 in bucket 1, 1003 in 0.

    The flow is switched on, so the events get their seals.
    """
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.listed-copy"})
        assert flow is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": flow.id, "setting": "on", "value": "on"})
        dataset = pushed_dataset(tx, f"{package}.listed")
        store_events(tx, dataset, [Event(f"evt-{each}", record={"id": each}) for each in order_ids])


def test_a_comparison_reads_and_seals_while_a_buckets_events_wait_for_their_seal(
    store: Store, tenant: Context, package: str
):
    """Events are sealed beside the comparison of their slice (newest-version-wins, design decision 5)."""
    events_waiting(store, tenant, package, 1001)  # in bucket 1
    claimed = claimed_plan(store, tenant, package, "listed")

    planned(store, tenant, claimed)

    whole = the_slice(store, tenant, package, "listed", "bucket:2", {})
    assert tasks_of(store, tenant, claimed)[0] == Task("plan", "done", None)
    assert [task.kind for task in tasks_of(store, tenant, claimed) if task.partition_id == whole] == ["read", "seal"]


def test_a_plan_of_a_pushed_dataset_whose_flow_has_no_schedule_adds_no_read(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "unscheduled")

    planned(store, tenant, claimed)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "done", None)]


def test_a_plan_of_a_full_read_split_by_its_keys_hash_fails_its_run_saying_why(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "hashed")

    planned(store, tenant, claimed)

    assert attempts_of(store, tenant, claimed) == [
        Attempt(
            "failed",
            "a full read of a dataset split by partition= is not built yet; read it from a table, or find its"
            " changes with a cursor",
        )
    ]
    assert run_state(store, tenant, claimed) == "failed"


def test_a_plan_whose_lease_was_lost_writes_nothing(
    store: Store, tenant: Context, package: str, force_task: Callable[..., None]
):
    claimed = claimed_plan(store, tenant, package)
    force_task(tenant, claimed.id, claim_token=new_id())  # another worker claimed it since

    with pytest.raises(LeaseLostError):
        planned(store, tenant, claimed)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "claimed", None)]


def test_a_plan_of_a_run_cancelled_meanwhile_ends_cancelled(
    store: Store, tenant: Context, package: str, force_run: Callable[..., None]
):
    claimed = claimed_plan(store, tenant, package)
    assert claimed.run_id is not None
    force_run(tenant, claimed.run_id, state="cancelled")

    planned(store, tenant, claimed)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "cancelled", None)]


@contextmanager
def slice_being_added(store: Store, tenant: Context, package: str, dataset: str) -> Generator[None]:
    """Another transaction adding the dataset's slice "All", left open while the block runs."""
    added = threading.Event()
    done = threading.Event()

    def add() -> None:
        with store.transaction(tenant) as tx:
            entry = tx.fetch_one(Id, _ENTRY, {"name": f"{package}.{dataset}"})
            assert entry is not None
            ensure_partition(tx, entry.id, parse_scheme(""), {})
            added.set()
            done.wait(10)

    holder = threading.Thread(target=add)
    holder.start()
    added.wait(10)
    try:
        yield
    finally:
        done.set()
        holder.join(10)


def test_a_plan_over_its_time_limit_is_rolled_back_and_tried_again(store: Store, tenant: Context, package: str):
    claimed = claimed_plan(store, tenant, package)

    with slice_being_added(store, tenant, package, "orders"):  # the plan waits for it
        planned(store, tenant, claimed, time_limit_s=0.2)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "queued", None)]
    assert attempts_of(store, tenant, claimed) == [Attempt("retried", "over its time limit")]


def test_a_plan_ending_is_logged_naming_its_tenant_task_run_and_kind(
    store: Store, tenant: Context, package: str, caplog: pytest.LogCaptureFixture
):
    claimed = claimed_plan(store, tenant, package)
    caplog.set_level(logging.INFO, logger="fcon.worker")

    planned(store, tenant, claimed)

    assert f"tenant {tenant.tenant_id}: plan task {claimed.id} of run {claimed.run_id} done" in caplog.messages
    assert str(claimed.claim_token) not in caplog.text


def test_a_plan_whose_slice_has_another_runs_seal_open_waits_for_it(store: Store, tenant: Context, package: str):
    planned(store, tenant, claimed_plan(store, tenant, package))  # its seal open until its read ends
    claimed = claimed_plan(store, tenant, package)

    planned(store, tenant, claimed)

    assert [task.kind for task in tasks_of(store, tenant, claimed)] == ["plan"]  # no read without its own seal
    assert attempts_of(store, tenant, claimed) == [Attempt("retried", "another run's seal of the slice is still open")]
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Tries, _TRIES, {"id": claimed.id})
    assert found == Tries("queued", 0)  # waiting for the other run spends no try


# -- a dataset read from a table (issue 94, design decision 3) -------------------------------------------


def store_slice(store: Store, tenant: Context, package: str, name: str) -> UUID:
    return the_slice(store, tenant, package, "sales", "store", {"store": name})


def test_a_plan_of_a_run_of_one_slice_reads_and_seals_that_slice(store: Store, tenant: Context, package: str):
    claimed = claimed_plan(store, tenant, package, "sales", {"store": "store-02"})

    planned(store, tenant, claimed)

    store_02 = store_slice(store, tenant, package, "store-02")
    assert tasks_of(store, tenant, claimed) == [
        Task("plan", "done", None),
        Task("read", "queued", store_02),
        Task("seal", "queued", store_02),
    ]


def test_a_plan_of_a_run_by_hand_reads_and_seals_every_rows_slice(store: Store, tenant: Context, package: str):
    claimed = claimed_plan(store, tenant, package, "sales")

    planned(store, tenant, claimed)

    slices = [store_slice(store, tenant, package, name) for name in ("store-01", "store-02")]
    assert sorted((task.kind, str(task.partition_id)) for task in tasks_of(store, tenant, claimed)[1:]) == sorted(
        (kind, str(each)) for each in slices for kind in ("read", "seal")
    )


def test_a_plan_comparing_pushed_data_its_source_cannot_fetch_fails_its_run_saying_why(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "unfetched")

    planned(store, tenant, claimed)

    assert attempts_of(store, tenant, claimed) == [
        Attempt(
            "failed",
            f"the flow {package}.unfetched-copy compares the pushed dataset {package}.unfetched on a schedule, and its"
            " source can't fetch a record by its key. Add fetch(ctx, keys) to the source, or take the flow's schedule"
            " away.",
        )
    ]


# -- read once, through the dataset's whole slice (several-triggers, design decision 3) ------------


def by_bucket_slice(store: Store, tenant: Context, package: str, values: dict[str, object]) -> UUID:
    return the_slice(store, tenant, package, "by-bucket", "bucket:2", values)


def test_a_poll_of_a_dataset_split_by_its_keys_hash_reads_and_seals_once_through_its_whole_slice(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "by-bucket")

    planned(store, tenant, claimed)

    whole = by_bucket_slice(store, tenant, package, {})
    assert tasks_of(store, tenant, claimed) == [
        Task("plan", "done", None),
        Task("read", "queued", whole),
        Task("seal", "queued", whole),
    ]
    assert triggers_of(store, tenant, claimed) == {"poll"}


def test_a_poll_of_a_dataset_split_by_a_value_fails_its_run_saying_it_is_not_built_yet(
    store: Store, tenant: Context, package: str
):
    """A record could move between slices there: left for a later change, as before (the owner, 29-Dec-2026)."""
    claimed = claimed_plan(store, tenant, package, "by-shop")

    planned(store, tenant, claimed)

    assert attempts_of(store, tenant, claimed) == [
        Attempt(
            "failed",
            "planning a dataset split by a day, a month or a value is not built yet; read it from a table, or split"
            " it by its key's hash",
        )
    ]
    assert run_state(store, tenant, claimed) == "failed"


def test_a_comparison_run_reads_and_seals_once_through_the_whole_slice_as_a_comparison(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "by-bucket", is_comparison=True)

    planned(store, tenant, claimed)

    whole = by_bucket_slice(store, tenant, package, {})
    assert tasks_of(store, tenant, claimed)[1:] == [Task("read", "queued", whole), Task("seal", "queued", whole)]
    assert triggers_of(store, tenant, claimed) == {"poll", "comparison"}  # its plan is a poll's: it reads nothing


def test_a_comparison_run_beside_a_polls_open_seal_reads_and_seals(store: Store, tenant: Context, package: str):
    """A slice has one open run seal of each kind (ADR 0061, point 3): a poll's never holds up a comparison's plan."""
    planned(store, tenant, claimed_plan(store, tenant, package, "by-bucket"))  # its seal open until its read ends
    claimed = claimed_plan(store, tenant, package, "by-bucket", is_comparison=True)

    planned(store, tenant, claimed)

    assert [task.kind for task in tasks_of(store, tenant, claimed)] == ["plan", "read", "seal"]


def test_a_comparison_run_whose_source_cannot_list_fails_its_run_in_the_words_of_the_check(
    store: Store, tenant: Context, package: str
):
    claimed = claimed_plan(store, tenant, package, "unlisted", is_comparison=True)

    planned(store, tenant, claimed)

    assert attempts_of(store, tenant, claimed) == [
        Attempt(
            "failed",
            f"a comparison of {package}.unlisted needs a source that lists every record and fetches a record by its"
            " id. Add list_all(ctx) to the source, or take compare= away.",
        )
    ]
    assert run_state(store, tenant, claimed) == "failed"


def test_a_plan_whose_database_fails_is_tried_again_spending_no_try(
    store: Store, tenant: Context, package: str, monkeypatch: pytest.MonkeyPatch
):
    claimed = claimed_plan(store, tenant, package)

    def failing(*_: object) -> None:
        raise BusyError

    monkeypatch.setattr("fcon_server.worker.plans._plan", failing)

    planned(store, tenant, claimed)

    assert tasks_of(store, tenant, claimed) == [Task("plan", "queued", None)]
    [attempt] = attempts_of(store, tenant, claimed)
    assert attempt.outcome == "retried"
