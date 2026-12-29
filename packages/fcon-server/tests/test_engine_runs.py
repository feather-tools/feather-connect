"""Runs (engine-core tasks 6.1 to 6.7, design decision 5; #42 round 3's run states).

A run is added queued, skipped with its reason, or, for a day's run, running. It goes running at
its first plan claim and finishes in the transaction that makes its last plan, read or seal task
terminal, with the run's row locked first. Every test starts with no other tenant's task queued.
"""

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.engine.attempts import LastingError, fail, finish
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.operators import cancel_task
from fcon_server.engine.runs import NewRun, add_run, cancel_run, close_day_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` and `force_run` fixtures

SCHEDULED = datetime(2026, 12, 2, 6, tzinfo=UTC)
SETTINGS = default_settings()


@dataclass(frozen=True)
class RunRow:
    state: str
    skip_reason: str | None


RUN_ROW = "SELECT state, skip_reason FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def read_run(store: Store, tenant: Context, run_id: UUID) -> RunRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(RunRow, RUN_ROW, {"id": run_id})
    assert row is not None
    return row


def added(store: Store, tenant: Context, run: NewRun) -> UUID:
    """Adds `run` and gives its id."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, run)
    assert run_id is not None
    return run_id


def scheduled_run(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    """Adds a queued scheduled run of the flow and gives its id."""
    return added(store, tenant, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=SCHEDULED))


def task_of(store: Store, tenant: Context, run_id: UUID, flow_id: UUID, kind: TaskKind = "plan") -> UUID:
    """Adds a queued task of the run, of `kind`, and gives its id."""
    with store.transaction(tenant) as tx:
        task_id = add_task(tx, NewTask(kind=kind, flow_id=flow_id, package_version="1.0.0", run_id=run_id))
    assert task_id is not None
    return task_id


def claim_one(store: Store, tenant: Context) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


@dataclass(frozen=True)
class Version:
    row_version: int


def cancel(store: Store, tenant: Context, task_id: UUID) -> None:
    """Cancels the task as an operator who just read it."""
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Version,
            "SELECT row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
        assert row is not None
        cancel_task(tx, task_id, row.row_version)


def running_run(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask) -> UUID:
    """Adds a scheduled run of the flow, running, and gives its id."""
    run_id = scheduled_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="running")
    return run_id


# -- creating a run (task 6.1) -------------------------------------------------------


def test_a_run_is_added_queued(store: Store, tenant: Context, flow_id: UUID):
    run_id = added(store, tenant, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=SCHEDULED))

    assert read_run(store, tenant, run_id) == RunRow("queued", None)


def test_a_skipped_run_is_added_with_its_reason(store: Store, tenant: Context, flow_id: UUID):
    run = NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=SCHEDULED, skip_reason="previous run still going")

    run_id = added(store, tenant, run)

    assert read_run(store, tenant, run_id) == RunRow("skipped", "previous run still going")


def test_a_days_run_is_added_running(store: Store, tenant: Context, flow_id: UUID):
    run = NewRun(flow_id=flow_id, started_by="day", day=date(2026, 12, 2), time_zone="Europe/Paris")

    run_id = added(store, tenant, run)

    assert read_run(store, tenant, run_id).state == "running"


# -- starting a run (task 6.2) -------------------------------------------------------


def test_a_run_goes_running_at_its_first_plan_claim(store: Store, tenant: Context, flow_id: UUID):
    run_id = scheduled_run(store, tenant, flow_id)
    task_of(store, tenant, run_id, flow_id)
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        start_run(tx, run_id)

    assert (claimed.run_id, read_run(store, tenant, run_id).state) == (run_id, "running")


@pytest.mark.parametrize("state", ["running", "cancelled", "succeeded"])
def test_starting_a_run_no_longer_queued_leaves_it_as_it_is(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, state: str
):
    run_id = scheduled_run(store, tenant, flow_id)
    force_run(tenant, run_id, state=state)

    with store.transaction(tenant) as tx:
        start_run(tx, run_id)

    assert read_run(store, tenant, run_id).state == state


# -- finishing a run (task 6.3) ------------------------------------------------------


def test_a_run_succeeds_when_its_last_task_is_done(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_a_plan_adds_its_reads_and_ends_in_one_transaction(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """The plan's effect: the run, locked to add the reads, is locked again by the plan's ending."""
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id)
    plan = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        read = add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version="1.0.0", run_id=run_id))
        finish(tx, plan)

    assert read is not None and read_run(store, tenant, run_id).state == "running"


def test_a_run_stays_running_while_one_of_its_tasks_is_open(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "running"


def test_a_run_fails_when_its_last_task_ends_after_one_failed(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, force_task: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    force_task(tenant, task_of(store, tenant, run_id, flow_id, "read"), state="failed")
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_run_fails_when_its_last_task_fails(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        fail(tx, claimed, LastingError("the source refused the sign-in"))

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_run_finishes_when_its_last_task_is_cancelled(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, force_task: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    force_task(tenant, task_of(store, tenant, run_id, flow_id, "read"), state="failed")
    last = task_of(store, tenant, run_id, flow_id, "read")

    cancel(store, tenant, last)

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_run_succeeds_when_its_tasks_ended_some_cancelled_one_done(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """The owner's answer 1 on #43 (3-Dec-2026): cancelled tasks don't stop a run succeeding."""
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)
    cancel(store, tenant, task_of(store, tenant, run_id, flow_id, "read"))

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_a_run_whose_tasks_were_all_cancelled_is_cancelled(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """None done, none failed: nothing ran, so the run ends cancelled rather than staying open."""
    run_id = running_run(store, tenant, flow_id, force_run)

    cancel(store, tenant, task_of(store, tenant, run_id, flow_id, "read"))

    assert read_run(store, tenant, run_id).state == "cancelled"


def test_a_queued_run_whose_plan_task_is_cancelled_ends_cancelled(store: Store, tenant: Context, flow_id: UUID):
    """Review round 2: a queued run (behind another, or not yet started) doesn't stay queued with nothing open."""
    run_id = scheduled_run(store, tenant, flow_id)

    cancel(store, tenant, task_of(store, tenant, run_id, flow_id))

    assert read_run(store, tenant, run_id).state == "cancelled"


def test_a_failed_run_is_final(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)
    force_run(tenant, run_id, state="failed")

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_deliver_task_does_not_hold_its_run_open(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)
    with store.transaction(tenant) as tx:
        add_task(
            tx,
            NewTask(
                kind="deliver", flow_id=flow_id, package_version="1.0.0", run_id=run_id, delivery_id=a_delivery(tx)
            ),
        )

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_a_finished_run_is_logged_with_its_tenant_and_flow(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, caplog: pytest.LogCaptureFixture
):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with caplog.at_level("INFO", logger="fcon.engine"), store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert [record.getMessage() for record in caplog.records if record.name == "fcon.engine"] == [
        f"tenant {tenant.tenant_id}: run {run_id} of flow {flow_id} succeeded"
    ]


# -- two last tasks ending at once (task 6.4) ----------------------------------------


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


def wait_until_a_transaction_waits(database_url: str, statement: str = FOR_A_RUN) -> None:
    """Returns once another connection waits for a lock in a statement `LIKE statement`; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as connection:
        while time.monotonic() < deadline:
            row = connection.execute(WAITING_FOR_A_LOCK, {"statement": statement}).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail(f"no transaction ever waited for a lock in {statement}")


def test_two_last_tasks_ending_at_once_finish_the_run_exactly_once(
    database_url: str, tenant: Context, flow_id: UUID, force_run: ForceTask, caplog: pytest.LogCaptureFixture
):
    store = Store(_OwnConnections(database_url), FixedClock(datetime.now(UTC)), new_id)
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    task_of(store, tenant, run_id, flow_id, "read")
    first, second = claim_one(store, tenant), claim_one(store, tenant)

    def finish_second() -> None:
        with store.transaction(tenant) as tx:
            finish(tx, second)

    other = threading.Thread(target=finish_second)
    with caplog.at_level("INFO", logger="fcon.engine"):
        with store.transaction(tenant) as tx:
            finish(tx, first)
            other.start()
            wait_until_a_transaction_waits(database_url)
        other.join(timeout=10)

    finished = [record for record in caplog.records if record.name == "fcon.engine"]
    assert (read_run(store, tenant, run_id).state, len(finished)) == ("succeeded", 1)


# -- the overlap queue (task 6.5) ----------------------------------------------------


@dataclass(frozen=True)
class TaskState:
    state: str
    waiting_reason: str | None


TASK_STATE = "SELECT state, waiting_reason FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def task_state(store: Store, tenant: Context, task_id: UUID) -> TaskState:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskState, TASK_STATE, {"id": task_id})
    assert row is not None
    return row


def queued_behind(  # the store, the flow, and which of its runs
    store: Store,
    tenant: Context,
    flow_id: UUID,
    at: datetime,
    slice_: dict[str, str] | None = None,
    *,
    is_comparison: bool = False,
) -> UUID:
    """Adds a scheduled run of the flow (of a slice, a comparison) at `at`, queued behind a run still going; gives its plan task's id."""
    run = NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=at, slice=slice_, is_comparison=is_comparison)
    run_id = added(store, tenant, run)
    plan = NewTask(kind="plan", flow_id=flow_id, package_version="1.0.0", run_id=run_id, waiting_reason="predecessor")
    with store.transaction(tenant) as tx:
        task_id = add_task(tx, plan)
    assert task_id is not None
    return task_id


def test_a_run_queued_behind_another_has_its_plan_task_waiting(store: Store, tenant: Context, flow_id: UUID):
    plan = queued_behind(store, tenant, flow_id, SCHEDULED)

    assert task_state(store, tenant, plan) == TaskState("waiting", "predecessor")


def test_finishing_a_run_wakes_the_plan_task_of_the_run_queued_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    earlier = added(store, tenant, NewRun(flow_id=flow_id, started_by="backfill"))
    force_run(tenant, earlier, state="running")
    task_of(store, tenant, earlier, flow_id, "read")
    claimed = claim_one(store, tenant)
    plan = queued_behind(store, tenant, flow_id, SCHEDULED)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert task_state(store, tenant, plan) == TaskState("queued", None)


def test_finishing_a_run_wakes_only_the_oldest_run_queued_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    earlier = added(store, tenant, NewRun(flow_id=flow_id, started_by="backfill"))
    force_run(tenant, earlier, state="running")
    task_of(store, tenant, earlier, flow_id, "read")
    claimed = claim_one(store, tenant)
    next_plan = queued_behind(store, tenant, flow_id, SCHEDULED)
    later_plan = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7))

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert (task_state(store, tenant, next_plan).state, task_state(store, tenant, later_plan).state) == (
        "queued",
        "waiting",
    )


def test_finishing_a_run_of_a_slice_wakes_only_the_run_of_that_slice_queued_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    earlier = added(store, tenant, NewRun(flow_id, "schedule", scheduled_at=SCHEDULED, slice={"store": "store-01"}))
    force_run(tenant, earlier, state="running")
    task_of(store, tenant, earlier, flow_id, "read")
    claimed = claim_one(store, tenant)
    other_slice = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7), {"store": "store-02"})
    same_slice = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=8), {"store": "store-01"})

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert (task_state(store, tenant, other_slice).state, task_state(store, tenant, same_slice).state) == (
        "waiting",
        "queued",
    )


def test_finishing_a_comparison_wakes_only_the_comparison_queued_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """Polls and comparisons are counted apart (several-triggers, design decision 2)."""
    earlier = added(store, tenant, NewRun(flow_id, "schedule", scheduled_at=SCHEDULED, is_comparison=True))
    force_run(tenant, earlier, state="running")
    task_of(store, tenant, earlier, flow_id, "read")
    claimed = claim_one(store, tenant)
    poll = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7))
    comparison = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=8), is_comparison=True)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert (task_state(store, tenant, poll).state, task_state(store, tenant, comparison).state) == (
        "waiting",
        "queued",
    )


def test_a_plan_task_cancelled_while_its_wake_waits_for_it_stays_cancelled(
    database_url: str, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    """The earlier run's end picked the plan task while it waited; an operator's cancel held its row, and commits first."""
    store = Store(_OwnConnections(database_url), FixedClock(datetime.now(UTC)), new_id)
    earlier = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, earlier, flow_id, "read")
    claimed = claim_one(store, tenant)
    plan = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7))

    def finish_the_earlier_run() -> None:
        with store.transaction(tenant) as tx:
            finish(tx, claimed)

    ending = threading.Thread(target=finish_the_earlier_run)
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            Version, "SELECT row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": plan}
        )
        assert version is not None
        cancel_task(tx, plan, version.row_version)
        ending.start()
        wait_until_a_transaction_waits(database_url, "%UPDATE fcon.task AS task%run.flow_id%")
    ending.join(timeout=10)

    assert task_state(store, tenant, plan).state == "cancelled"


# -- cancelling a run (task 6.6) -----------------------------------------------------


@dataclass(frozen=True)
class RunVersion:
    row_version: int


@dataclass(frozen=True)
class Flagged:
    state: str
    is_cancel_requested: bool


def cancel_the_run(store: Store, tenant: Context, run_id: UUID, *, by_overlap: bool = False) -> None:
    """Cancels the run at the row version it is at now, as an operator (or the scheduler) who just read it."""
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            RunVersion,
            "SELECT row_version FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": run_id},
        )
        assert row is not None
        cancel_run(tx, run_id, row.row_version, by_overlap=by_overlap)


def test_cancelling_a_run_cancels_it(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)

    cancel_the_run(store, tenant, run_id)

    assert read_run(store, tenant, run_id).state == "cancelled"


def test_cancelling_a_run_cancels_its_queued_and_waiting_tasks(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, force_task: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    queued = task_of(store, tenant, run_id, flow_id, "read")
    waiting = task_of(store, tenant, run_id, flow_id, "read")
    force_task(tenant, waiting, state="waiting", waiting_reason="budget")

    cancel_the_run(store, tenant, run_id)

    assert [task_state(store, tenant, task) for task in (queued, waiting)] == [TaskState("cancelled", None)] * 2


def test_cancelling_a_run_flags_its_claimed_tasks(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    cancel_the_run(store, tenant, run_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Flagged,
            "SELECT state, is_cancel_requested FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": claimed.id},
        )
    assert row == Flagged("claimed", True)


def test_cancelling_a_run_leaves_its_deliver_tasks(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)
    with store.transaction(tenant) as tx:
        deliver = add_task(
            tx,
            NewTask(
                kind="deliver", flow_id=flow_id, package_version="1.0.0", run_id=run_id, delivery_id=a_delivery(tx)
            ),
        )
    assert deliver is not None

    cancel_the_run(store, tenant, run_id)

    assert task_state(store, tenant, deliver).state == "queued"


@dataclass(frozen=True)
class Count:
    count: int


def test_cancelling_a_run_is_audited(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)

    cancel_the_run(store, tenant, run_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Count,
            "SELECT count(*) AS count FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.run'"
            " AND action = 'update' AND row_key = %(row_key)s",
            {"row_key": str(run_id)},
        )
    assert row == Count(1)


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled", "skipped"])
def test_an_ended_run_is_not_cancelled(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask, state: str):
    run_id = scheduled_run(store, tenant, flow_id)
    force_run(tenant, run_id, state=state, skip_reason="paused" if state == "skipped" else None)

    with pytest.raises(StateMoveError):
        cancel_the_run(store, tenant, run_id)

    assert read_run(store, tenant, run_id).state == state


@pytest.mark.parametrize(
    "run",
    [
        {"started_by": "readiness", "start_key": "2026-12-01"},
        {"started_by": "hand", "start_key": "by-hand-1"},
        {"started_by": "day", "day": date(2026, 12, 2), "time_zone": "Europe/Paris"},
    ],
    ids=lambda run: run["started_by"],
)
def test_overlap_never_cancels_a_readiness_hand_started_or_days_run(
    store: Store, tenant: Context, flow_id: UUID, run: dict[str, object]
):
    run_id = added(store, tenant, NewRun(flow_id=flow_id, **run))  # pyright: ignore[reportArgumentType]
    before = read_run(store, tenant, run_id)

    with pytest.raises(StateMoveError):
        cancel_the_run(store, tenant, run_id, by_overlap=True)

    assert read_run(store, tenant, run_id) == before


def test_an_operator_never_cancels_a_days_run(store: Store, tenant: Context, flow_id: UUID):
    """The owner's answer 4 on #43 (3-Dec-2026): switching the flow off ends its stream instead."""
    run_id = added(store, tenant, NewRun(flow_id=flow_id, started_by="day", day=date(2026, 12, 2), time_zone="UTC"))

    with pytest.raises(StateMoveError):
        cancel_the_run(store, tenant, run_id)

    assert read_run(store, tenant, run_id).state == "running"


def test_overlap_cancels_a_scheduled_run(store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask):
    run_id = running_run(store, tenant, flow_id, force_run)

    cancel_the_run(store, tenant, run_id, by_overlap=True)

    assert read_run(store, tenant, run_id).state == "cancelled"


def test_cancelling_a_running_run_wakes_the_run_queued_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    plan = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7))

    cancel_the_run(store, tenant, run_id)

    assert task_state(store, tenant, plan).state == "queued"


@dataclass(frozen=True)
class RunIdOf:
    run_id: UUID


def test_cancelling_a_queued_run_wakes_no_run_behind_it(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    running_run(store, tenant, flow_id, force_run)
    queued_plan = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=7))
    later_plan = queued_behind(store, tenant, flow_id, SCHEDULED.replace(hour=8))
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            RunIdOf, "SELECT run_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": queued_plan}
        )
    assert row is not None
    cancel_the_run(store, tenant, row.run_id)

    assert task_state(store, tenant, later_plan).state == "waiting"


def test_a_run_s_cancel_at_a_version_since_changed_is_refused_as_changed_whatever_the_state_now(
    store: Store, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    run_id = running_run(store, tenant, flow_id, force_run)
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            RunVersion,
            "SELECT row_version FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": run_id},
        )
    assert row is not None
    cancel_the_run(store, tenant, run_id)  # someone else's cancel, after the page read the run

    with pytest.raises(ChangedBySomeoneElseError), store.transaction(tenant) as tx:
        cancel_run(tx, run_id, row.row_version)


def test_cancelling_a_run_that_is_not_there_is_refused(store: Store, tenant: Context):
    with pytest.raises(NotFoundError), store.transaction(tenant) as tx:
        cancel_run(tx, new_id(), 1)


# -- a day's run (task 6.7) ----------------------------------------------------------

DAY = date(2026, 12, 2)


def days_run(store: Store, tenant: Context, flow_id: UUID, time_zone: str = "Europe/Paris") -> UUID:
    """Adds the flow's day's run for `DAY` in `time_zone` (it starts running) and gives its id."""
    return added(store, tenant, NewRun(flow_id=flow_id, started_by="day", day=DAY, time_zone=time_zone))


def seal_task_of(
    store: Store, tenant: Context, run_id: UUID, flow_id: UUID, partition_id: UUID, force_task: ForceTask, state: str
) -> None:
    """Adds a seal task of the run for the partition, in `state`."""
    with store.transaction(tenant) as tx:
        task_id = add_task(
            tx, NewTask(kind="seal", flow_id=flow_id, package_version="1.0.0", run_id=run_id, partition_id=partition_id)
        )
    assert task_id is not None
    claim_columns = {"claim_token": new_id(), "lease_ends_at": datetime(2100, 1, 1, tzinfo=UTC)}
    force_task(tenant, task_id, state=state, **(claim_columns if state == "claimed" else {}))


def close_at(store_source: ConnectionSource, tenant: Context, run_id: UUID, at: datetime) -> None:
    """Closes the day's run if it is due, with the application's clock at `at`."""
    with Store(store_source, FixedClock(at), new_id).transaction(tenant) as tx:
        close_day_run(tx, run_id)


AFTER_THE_DAY = datetime(2026, 12, 2, 23, 30, tzinfo=UTC)  # 00:30 on 3 December in Paris


def test_a_failed_task_does_not_end_a_days_run(store: Store, tenant: Context, flow_id: UUID):
    run_id = days_run(store, tenant, flow_id)
    task_of(store, tenant, run_id, flow_id, "read")
    claimed = claim_one(store, tenant)

    with store.transaction(tenant) as tx:
        fail(tx, claimed, LastingError("the source refused the sign-in"))

    assert read_run(store, tenant, run_id).state == "running"


def test_a_days_run_closes_after_its_day_ends_with_its_seal_tasks_done(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "done")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_a_days_run_stays_open_until_its_day_ends_in_the_flows_time_zone(
    store: Store, store_source: ConnectionSource, tenant: Context, flow_id: UUID
):
    run_id = days_run(store, tenant, flow_id, "America/New_York")

    close_at(store_source, tenant, run_id, datetime(2026, 12, 3, 2, tzinfo=UTC))  # 21:00 on 2 December there

    assert read_run(store, tenant, run_id).state == "running"


@pytest.mark.parametrize("state", ["queued", "claimed", "waiting"])
def test_a_days_run_stays_open_while_a_seal_task_is_not_done(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
    state: str,
):
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "done")
    partition = new_partition(tenant)
    if state == "waiting":
        with store.transaction(tenant) as tx:
            add_task(
                tx,
                NewTask(
                    kind="seal",
                    flow_id=flow_id,
                    package_version="1.0.0",
                    run_id=run_id,
                    partition_id=partition,
                    waiting_reason="budget",
                ),
            )
    else:
        seal_task_of(store, tenant, run_id, flow_id, partition, force_task, state)

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "running"


def test_a_days_run_closes_with_a_cancelled_seal_task(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """A cancelled seal task has ended: it no longer holds the day's run open."""
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "done")
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "cancelled")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_a_days_run_closes_failed_when_one_of_its_tasks_failed(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "done")
    force_task(tenant, task_of(store, tenant, run_id, flow_id, "read"), state="failed")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_days_run_closes_failed_with_a_failed_seal_task(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """The owner's answer 3 on #43 (3-Dec-2026): a failed seal task has ended; it no longer holds the run open."""
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "failed")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "failed"


def test_a_failed_deliver_task_does_not_fail_a_days_run(
    store: Store,
    store_source: ConnectionSource,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """The owner's answer 3 on #43 (3-Dec-2026): only a failed plan, read or seal task fails it."""
    run_id = days_run(store, tenant, flow_id)
    seal_task_of(store, tenant, run_id, flow_id, new_partition(tenant), force_task, "done")
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
    deliver = NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", run_id=run_id, delivery_id=delivery_id)
    with store.transaction(tenant) as tx:
        deliver_id = add_task(tx, deliver)
    assert deliver_id is not None
    force_task(tenant, deliver_id, state="failed")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "succeeded"


def test_closing_a_days_run_that_has_closed_changes_nothing(
    store: Store, store_source: ConnectionSource, tenant: Context, flow_id: UUID, force_run: ForceTask
):
    run_id = days_run(store, tenant, flow_id)
    force_run(tenant, run_id, state="failed")

    close_at(store_source, tenant, run_id, AFTER_THE_DAY)

    assert read_run(store, tenant, run_id).state == "failed"
