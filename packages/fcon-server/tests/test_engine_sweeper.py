"""The sweeper's jobs (engine-core tasks 8.1 to 8.4; #42 round 3).

Each job scans every tenant's rows through the store's one way across tenants, then writes each
row it found in a transaction of that row's tenant: it reclaims expired leases, catches missed
wakes and closes day runs whose day has ended. Every job is safe to run twice. The scans see other
tests' rows too, so each test looks only at its own tenant's. Every test starts with no other
tenant's task queued.
"""

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.delivery.recording import WORKER_DIED
from fcon_server.engine.attempts import finish
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.sweeper import catch_missed_wakes, close_ended_day_runs, reclaim_expired_leases
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.engine.waits import wake
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DELIVERY_ATTEMPT
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` and `force_run` fixtures

SCHEDULED = datetime(2026, 12, 2, 6, tzinfo=UTC)
SETTINGS = default_settings()
EXPIRED = datetime.now(UTC) - timedelta(hours=1)


@dataclass(frozen=True)
class TaskRow:
    state: str
    claim_count: int
    updated_by: str
    row_version: int


TASK_ROW = """
    SELECT state, claim_count, updated_by, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class RunRow:
    state: str
    row_version: int


RUN_ROW = "SELECT state, row_version FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class RunOfTask:
    run_id: UUID


RUN_OF_TASK = "SELECT run_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def read_task(store: Store, tenant: Context, task_id: UUID) -> TaskRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskRow, TASK_ROW, {"id": task_id})
    assert row is not None
    return row


def read_run(store: Store, tenant: Context, run_id: UUID) -> RunRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(RunRow, RUN_ROW, {"id": run_id})
    assert row is not None
    return row


def a_run(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    scheduled_at: datetime = SCHEDULED,
    slice_: dict[str, str] | None = None,
    *,
    is_comparison: bool = False,
) -> UUID:
    """Adds a queued scheduled run of the flow (of one slice, when given; a comparison) and gives its id."""
    run = NewRun(flow_id, "schedule", scheduled_at=scheduled_at, slice=slice_, is_comparison=is_comparison)
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, run)
    assert run_id is not None
    return run_id


def add(store: Store, tenant: Context, flow_id: UUID, kind: TaskKind = "deliver", run_id: UUID | None = None) -> UUID:
    """Adds a queued task of the flow, a deliver task unless `kind` says otherwise, and gives its id."""
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx) if kind == "deliver" else None
        task = NewTask(kind=kind, flow_id=flow_id, package_version="1.0.0", run_id=run_id, delivery_id=delivery_id)
        task_id = add_task(tx, task)
    assert task_id is not None
    return task_id


def claim_one(store: Store, tenant: Context) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def expired(store: Store, tenant: Context, force_task: ForceTask, task_id: UUID, **columns: object) -> None:
    """Claims the task `task_id`, the only one queued, and ends its lease an hour ago; `columns` sets more."""
    claimed = claim_one(store, tenant)
    assert claimed.id == task_id
    force_task(tenant, task_id, lease_ends_at=EXPIRED, **columns)


# -- reclaiming expired leases (task 8.1) ------------------------------------------


def test_a_task_whose_lease_expired_is_queued_again(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id).state == "queued"


def test_a_reclaim_keeps_the_claim_count(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, claim_count=2)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id).claim_count == 2


def test_a_reclaim_is_an_update_by_the_engine(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id)
    before = read_task(store, tenant, task_id)

    reclaim_expired_leases(store, tenant)

    row = read_task(store, tenant, task_id)
    assert (row.updated_by, row.row_version) == ("system:engine", before.row_version + 1)


def test_a_task_whose_lease_has_not_ended_is_left_claimed(store: Store, tenant: Context, flow_id: UUID):
    task_id = add(store, tenant, flow_id)
    claim_one(store, tenant)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id).state == "claimed"


def test_a_task_whose_lease_expired_at_its_third_claim_fails(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, claim_count=3)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id).state == "failed"


@dataclass(frozen=True)
class DeliveryRow:
    state: str
    reason: str | None


def delivery_of(store: Store, tenant: Context, task_id: UUID) -> DeliveryRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            DeliveryRow,
            "SELECT d.state, d.reason FROM fcon.task AS t JOIN fcon.delivery AS d"
            " ON d.tenant_id = t.tenant_id AND d.id = t.delivery_id"
            " WHERE t.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND t.id = %(id)s",
            {"id": task_id},
        )
    assert row is not None
    return row


def test_a_deliver_task_failed_by_the_reclaim_fails_its_delivery_saying_what_to_do(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, claim_count=3)

    reclaim_expired_leases(store, tenant)

    assert delivery_of(store, tenant, task_id).state == "failed"
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Message,
            "SELECT a.error_message FROM fcon.task AS t JOIN fcon.delivery_attempt AS a"
            " ON a.tenant_id = t.tenant_id AND a.delivery_id = t.delivery_id"
            " WHERE t.tenant_id = %(tenant_id)s AND a.tenant_id = %(tenant_id)s AND t.id = %(id)s",
            {"id": task_id},
        )
    assert found == Message(WORKER_DIED)


@dataclass(frozen=True)
class Message:
    error_message: str | None


@dataclass(frozen=True)
class DeliveryOfTask:
    delivery_id: UUID


def delivery_id_of(store: Store, tenant: Context, task_id: UUID) -> UUID:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            DeliveryOfTask,
            "SELECT delivery_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert found is not None
    return found.delivery_id


def test_a_deliver_task_at_its_third_claim_waits_while_its_attempt_holds_a_live_lease(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, claim_count=3)
    delivery_id = delivery_id_of(store, tenant, task_id)
    with store.transaction(tenant) as tx:  # its worker renewed the attempt, then died before renewing the task
        live = {"state": "running", "started_at": tx.now(), "lease_ends_at": datetime.now(UTC) + timedelta(minutes=5)}
        tx.insert(DELIVERY_ATTEMPT, {"delivery_id": delivery_id, "number": 1, **live})

    reclaim_expired_leases(store, tenant)

    assert (read_task(store, tenant, task_id).state, delivery_of(store, tenant, task_id).state) == (
        "claimed",  # left as it is, its crashes kept, until the attempt's lease runs out
        "waiting",
    )


def test_a_deliver_task_failed_by_the_reclaim_leaves_a_delivery_that_has_ended(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, force_delivery: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, claim_count=3)
    found = delivery_id_of(store, tenant, task_id)
    force_delivery(tenant, found, state="skipped")

    reclaim_expired_leases(store, tenant)

    assert (read_task(store, tenant, task_id).state, delivery_of(store, tenant, task_id).state) == ("failed", "skipped")


def test_a_read_failed_by_the_reclaim_fails_its_run(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, force_run: ForceTask
):
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    read = add(store, tenant, flow_id, kind="read", run_id=run_id)
    expired(store, tenant, force_task, read, claim_count=3)

    reclaim_expired_leases(store, tenant)

    assert read_run(store, tenant, run_id).state == "failed"


def a_seal(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, partition_id: UUID, *, is_hosted: bool = True
) -> UUID:
    """Adds a queued seal task of the slice to the run, an event seal unless `is_hosted` is false, and gives its id."""
    with store.transaction(tenant) as tx:
        task = NewTask("seal", flow_id, "1.0.0", run_id=run_id, partition_id=partition_id, is_hosted=is_hosted)
        task_id = add_task(tx, task)
    assert task_id is not None
    return task_id


def test_a_seal_whose_lease_expired_while_its_slices_next_seal_is_queued_ends_for_it(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    first = a_seal(store, tenant, flow_id, run_id, partition_id)
    expired(store, tenant, force_task, first)
    a_seal(store, tenant, flow_id, run_id, partition_id)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, first).state == "cancelled"


def test_an_event_seal_whose_lease_expired_while_only_a_comparisons_seal_is_queued_is_queued_again(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """A comparison's seal never takes an event seal's events (newest-version-wins, design decision 5)."""
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    event_seal = a_seal(store, tenant, flow_id, run_id, partition_id)
    expired(store, tenant, force_task, event_seal)
    a_seal(store, tenant, flow_id, run_id, partition_id, is_hosted=False)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, event_seal).state == "queued"


def test_a_comparisons_seal_whose_lease_expired_while_an_event_seal_is_queued_is_queued_again(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """Fault test 8's case: the comparison's seal is returned beside the slice's queued event seal."""
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    comparison = a_seal(store, tenant, flow_id, run_id, partition_id, is_hosted=False)
    expired(store, tenant, force_task, comparison)
    a_seal(store, tenant, flow_id, run_id, partition_id)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, comparison).state == "queued"


def test_a_batch_seal_whose_lease_expired_while_its_slices_next_seal_is_queued_is_not_cancelled(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """A batch seal seals only its own run's reads, so the next one cannot take its work over (review F2)."""
    first_run, next_run = a_run(store, tenant, flow_id), a_run(store, tenant, flow_id, SCHEDULED + timedelta(hours=1))
    force_run(tenant, first_run, state="running")
    force_run(tenant, next_run, state="running")
    partition_id = new_partition(tenant)
    first = a_seal(store, tenant, flow_id, first_run, partition_id, is_hosted=False)
    expired(store, tenant, force_task, first)
    a_seal(store, tenant, flow_id, next_run, partition_id, is_hosted=False)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, first).state != "cancelled"


def test_a_task_whose_lease_expired_after_a_cancel_was_asked_for_is_cancelled(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id, is_cancel_requested=True)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id).state == "cancelled"


def test_a_read_cancelled_by_the_reclaim_finishes_its_run(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, force_run: ForceTask
):
    """Its other read failed, so the cancelled one was the last open: the run fails."""
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    force_task(tenant, add(store, tenant, flow_id, kind="read", run_id=run_id), state="failed")
    read = add(store, tenant, flow_id, kind="read", run_id=run_id)
    expired(store, tenant, force_task, read, is_cancel_requested=True)

    reclaim_expired_leases(store, tenant)

    assert read_run(store, tenant, run_id).state == "failed"


# -- catching missed wakes (task 8.2) ------------------------------------------------


def queued_behind(
    store: Store, tenant: Context, flow_id: UUID, hours_later: int, slice_: dict[str, str] | None = None
) -> UUID:
    """Adds a run of the flow queued behind another, `hours_later` than the first, and gives its plan task's id."""
    run_id = a_run(store, tenant, flow_id, SCHEDULED + timedelta(hours=hours_later), slice_)
    task = NewTask(kind="plan", flow_id=flow_id, package_version="1.0.0", run_id=run_id, waiting_reason="predecessor")
    with store.transaction(tenant) as tx:
        plan = add_task(tx, task)
    assert plan is not None
    return plan


def test_a_queued_run_whose_earlier_run_finished_is_woken(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    force_run(tenant, a_run(store, tenant, flow_id), state="succeeded")
    plan = queued_behind(store, tenant, flow_id, 1)

    catch_missed_wakes(store, tenant)

    assert read_task(store, tenant, plan).state == "queued"


def test_a_queued_run_behind_a_running_run_stays_waiting(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    force_run(tenant, a_run(store, tenant, flow_id), state="running")
    plan = queued_behind(store, tenant, flow_id, 1)

    catch_missed_wakes(store, tenant)

    assert read_task(store, tenant, plan).state == "waiting"


def test_only_the_oldest_queued_run_of_a_flow_is_woken(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    force_run(tenant, a_run(store, tenant, flow_id), state="succeeded")
    oldest, next_one = queued_behind(store, tenant, flow_id, 1), queued_behind(store, tenant, flow_id, 2)

    catch_missed_wakes(store, tenant)

    assert (read_task(store, tenant, oldest).state, read_task(store, tenant, next_one).state) == ("queued", "waiting")


def test_a_queued_comparison_is_woken_while_a_poll_is_going(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """Polls and comparisons are counted apart (several-triggers, design decision 2)."""
    force_run(tenant, a_run(store, tenant, flow_id, is_comparison=True), state="succeeded")
    force_run(tenant, a_run(store, tenant, flow_id), state="running")
    run_id = a_run(store, tenant, flow_id, SCHEDULED + timedelta(hours=1), is_comparison=True)
    task = NewTask(kind="plan", flow_id=flow_id, package_version="1.0.0", run_id=run_id, waiting_reason="predecessor")
    with store.transaction(tenant) as tx:
        plan = add_task(tx, task)
    assert plan is not None

    catch_missed_wakes(store, tenant)

    assert read_task(store, tenant, plan).state == "queued"


def test_a_queued_run_of_a_slice_is_woken_while_another_slices_run_is_going(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    force_run(tenant, a_run(store, tenant, flow_id, slice_={"store": "store-01"}), state="succeeded")
    force_run(tenant, a_run(store, tenant, flow_id, SCHEDULED, {"store": "store-02"}), state="running")
    plan = queued_behind(store, tenant, flow_id, 1, {"store": "store-01"})

    catch_missed_wakes(store, tenant)

    assert read_task(store, tenant, plan).state == "queued"


# -- closing day runs (task 8.3) -----------------------------------------------------

NOW = datetime(2026, 12, 2, 6, tzinfo=UTC)  # the store's clock in these tests: the day's run decides by it


def day_run(store: Store, tenant: Context, flow_id: UUID, day: date, time_zone: str = "UTC") -> UUID:
    """Adds the flow's running day's run for `day` in `time_zone`, and gives its id."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="day", day=day, time_zone=time_zone))
    assert run_id is not None
    return run_id


def test_a_day_run_whose_day_has_ended_is_closed(store_source: ConnectionSource, tenant: Context, flow_id: UUID):
    store = Store(store_source, FixedClock(NOW), new_id)
    run_id = day_run(store, tenant, flow_id, date(2026, 12, 1))

    close_ended_day_runs(store, tenant)

    assert read_run(store, tenant, run_id).state == "succeeded"


@pytest.mark.parametrize(
    ("day", "time_zone"),
    [(date(2026, 12, 2), "UTC"), (date(2026, 12, 1), "Pacific/Pago_Pago")],
    ids=["today", "still yesterday in its time zone"],
)
def test_a_day_run_whose_day_has_not_ended_stays_running(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, day: date, time_zone: str
):
    store = Store(store_source, FixedClock(NOW), new_id)
    run_id = day_run(store, tenant, flow_id, day, time_zone)

    close_ended_day_runs(store, tenant)

    assert read_run(store, tenant, run_id).state == "running"


# -- one bad row never stops a sweep (review round 1) -------------------------------

UNKNOWN_TO_PYTHON = "PST"  # an abbreviation the database takes as a time zone, and zoneinfo doesn't


def test_a_day_run_that_cannot_be_closed_never_stops_the_others(
    store_source: ConnectionSource, tenant: Context, new_flow: Callable[[Context], UUID]
):
    store = Store(store_source, FixedClock(NOW), new_id)
    day_run(store, tenant, new_flow(tenant), date(2026, 11, 30), UNKNOWN_TO_PYTHON)
    closable = day_run(store, tenant, new_flow(tenant), date(2026, 11, 30))

    close_ended_day_runs(store, tenant)

    assert read_run(store, tenant, closable).state == "succeeded"


def test_a_row_the_sweeper_cannot_write_is_logged_with_its_tenant_and_run(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID, caplog: pytest.LogCaptureFixture
):
    store = Store(store_source, FixedClock(NOW), new_id)
    run_id = day_run(store, tenant, flow_id, date(2026, 11, 30), UNKNOWN_TO_PYTHON)

    with caplog.at_level("INFO", logger="fcon.engine"):
        close_ended_day_runs(store, tenant)

    assert [line.split(": ")[:2] for line in engine_lines(caplog, tenant)] == [
        [f"tenant {tenant.tenant_id}", f"day's run {run_id}"]
    ]


# -- safe to run twice, across tenants, logged (task 8.4) ----------------------------


def test_a_second_reclaim_changes_nothing(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    expired(store, tenant, force_task, task_id)
    reclaim_expired_leases(store, tenant)
    once = read_task(store, tenant, task_id)

    reclaim_expired_leases(store, tenant)

    assert read_task(store, tenant, task_id) == once


def test_a_second_catch_of_missed_wakes_changes_nothing(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    force_run(tenant, a_run(store, tenant, flow_id), state="succeeded")
    successor = queued_behind(store, tenant, flow_id, 1)
    catch_missed_wakes(store, tenant)
    once = read_task(store, tenant, successor)

    catch_missed_wakes(store, tenant)

    assert read_task(store, tenant, successor) == once


def test_a_second_close_of_ended_day_runs_changes_nothing(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID
):
    store = Store(store_source, FixedClock(NOW), new_id)
    run_id = day_run(store, tenant, flow_id, date(2026, 12, 1))
    close_ended_day_runs(store, tenant)
    once = read_run(store, tenant, run_id)

    close_ended_day_runs(store, tenant)

    assert read_run(store, tenant, run_id) == once


def test_a_reclaim_reaches_every_tenants_expired_leases(
    store: Store, new_tenant: Callable[[], Context], new_flow: Callable[[Context], UUID], force_task: ForceTask
):
    first, second, sweeper = new_tenant(), new_tenant(), new_tenant()
    tasks: dict[str, UUID] = {}
    for tenant in (first, second):
        tasks[tenant.tenant_id] = add(store, tenant, new_flow(tenant))
        expired(store, tenant, force_task, tasks[tenant.tenant_id])

    reclaim_expired_leases(store, sweeper)

    assert [read_task(store, tenant, tasks[tenant.tenant_id]).state for tenant in (first, second)] == [
        "queued",
        "queued",
    ]


def engine_lines(caplog: pytest.LogCaptureFixture, tenant: Context) -> list[str]:
    """The `fcon.engine` log lines about the tenant's rows."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "fcon.engine" and tenant.tenant_id in record.getMessage()
    ]


@pytest.mark.parametrize(
    ("claim_count", "line"),
    [(1, "lease expired, queued again"), (3, "lease expired, failed after 3 claims with no recorded end")],
    ids=["queued again", "failed"],
)
def test_a_reclaim_logs_the_tenant_run_task_and_kind(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    caplog: pytest.LogCaptureFixture,
    claim_count: int,
    line: str,
):
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    read = add(store, tenant, flow_id, kind="read", run_id=run_id)
    expired(store, tenant, force_task, read, claim_count=claim_count)

    with caplog.at_level("INFO", logger="fcon.engine"):
        reclaim_expired_leases(store, tenant)

    assert engine_lines(caplog, tenant)[0] == f"tenant {tenant.tenant_id}: read task {read} of run {run_id}: {line}"


def test_a_reclaims_log_never_names_the_token(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, caplog: pytest.LogCaptureFixture
):
    task_id = add(store, tenant, flow_id)
    claimed = claim_one(store, tenant)
    force_task(tenant, task_id, lease_ends_at=EXPIRED)

    with caplog.at_level("INFO", logger="fcon.engine"):
        reclaim_expired_leases(store, tenant)

    lines = engine_lines(caplog, tenant)
    assert lines and not [line for line in lines if str(claimed.claim_token) in line]


def test_a_caught_wake_logs_the_tenant_run_task_and_kind(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, caplog: pytest.LogCaptureFixture
):
    earlier = a_run(store, tenant, flow_id)
    force_run(tenant, earlier, state="succeeded")
    plan = queued_behind(store, tenant, flow_id, 1)
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(RunOfTask, RUN_OF_TASK, {"id": plan})
    assert row is not None

    with caplog.at_level("INFO", logger="fcon.engine"):
        catch_missed_wakes(store, tenant)

    assert engine_lines(caplog, tenant) == [
        f"tenant {tenant.tenant_id}: plan task {plan} of run {row.run_id}: missed wake caught, queued again"
    ]


class _OwnConnections:
    """A new connection per transaction, so two threads hold two transactions; a lock waited on over 10 s fails."""

    def __init__(self, url: str) -> None:
        self.url = url

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        with psycopg.connect(self.url, options="-c lock_timeout=10000") as connection:
            yield connection


WAITING_FOR_A_LOCK = """
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND wait_event_type = 'Lock' AND query LIKE %(statement)s
"""
FOR_A_RUN = "%FROM fcon.run%FOR UPDATE%"  # the run locked before its task (design decision 5)


def wait_until_the_sweeper_waits(database_url: str, statement: str) -> None:
    """Returns once another connection waits for a lock in a statement `LIKE statement`; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as connection:
        while time.monotonic() < deadline:
            row = connection.execute(WAITING_FOR_A_LOCK, {"statement": statement}).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail(f"the sweeper never waited for a lock in {statement}")


def test_a_read_finished_while_the_sweeper_waits_for_its_run_stays_done(
    database_url: str, tenant: Context, flow_id: UUID, force_task: ForceTask, force_run: ForceTask
):
    """The worker finishes just after its lease ended; the sweeper's scan saw it claimed, and its reclaim finds it done."""
    store = Store(_OwnConnections(database_url), FixedClock(datetime.now(UTC)), new_id)
    run_id = a_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    add(store, tenant, flow_id, kind="read", run_id=run_id)
    claimed = claim_one(store, tenant)
    force_task(tenant, claimed.id, lease_ends_at=EXPIRED)
    sweeper = threading.Thread(target=reclaim_expired_leases, args=(store, tenant))

    with store.transaction(tenant) as tx:
        finish(tx, claimed)
        sweeper.start()
        wait_until_the_sweeper_waits(database_url, FOR_A_RUN)
    sweeper.join(timeout=10)

    assert read_task(store, tenant, claimed.id).state == "done"


def test_a_task_woken_while_the_sweeper_waits_for_it_is_woken_once(
    database_url: str, tenant: Context, flow_id: UUID, force_run: ForceTask, caplog: pytest.LogCaptureFixture
):
    """The earlier run's end wakes it after the sweeper's scan saw it waiting; the sweeper's wake finds it queued."""
    store = Store(_OwnConnections(database_url), FixedClock(datetime.now(UTC)), new_id)
    force_run(tenant, a_run(store, tenant, flow_id), state="succeeded")
    successor = queued_behind(store, tenant, flow_id, 1)
    before = read_task(store, tenant, successor)
    sweeper = threading.Thread(target=catch_missed_wakes, args=(store, tenant))

    with caplog.at_level("INFO", logger="fcon.engine"):
        with store.transaction(tenant) as tx:
            wake(tx, successor)
            sweeper.start()
            wait_until_the_sweeper_waits(database_url, "%UPDATE fcon.task AS plan%")
        sweeper.join(timeout=10)

    caught = [record for record in caplog.records if str(successor) in record.getMessage()]
    assert (read_task(store, tenant, successor).row_version, caught) == (before.row_version + 1, [])
