"""An operator's cancel and retry of a task (engine-core tasks 5.1 and 5.2, design decision 3).

A queued or waiting task is cancelled at once; a claimed one gets its flag, and its worker ends
it as cancelled. An operator's retry requeues a failed deliver task, or a failed seal task of a
day's run still open. Both go through the store's helpers, with their audit record, at the row
version the operator read. Every test starts with no other tenant's task queued.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.attempts import finish_cancelled
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.operators import cancel_task, retry_task
from fcon_server.engine.runs import NewRun, StartedBy, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SETTINGS = default_settings()


@dataclass(frozen=True)
class TaskRow:
    state: str
    waiting_reason: str | None
    is_cancel_requested: bool
    not_before: datetime
    row_version: int


TASK_ROW = """
    SELECT state, waiting_reason, is_cancel_requested, not_before, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class Audit:
    action: str
    created_by: str


AUDITS = """
    SELECT action, created_by FROM fcon.audit
    WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.task' AND row_key = %(row_key)s
"""


@dataclass(frozen=True)
class Outcome:
    outcome: str


OUTCOMES = "SELECT outcome FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(task_id)s"


def deliver_task(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    """Adds a queued deliver task of the flow and gives its id."""
    with store.transaction(tenant) as tx:
        task_id = add_task(
            tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx))
        )
    assert task_id is not None
    return task_id


def claimed_task(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    """Adds a deliver task of the flow and claims it."""
    deliver_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def read(store: Store, tenant: Context, task_id: UUID) -> TaskRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskRow, TASK_ROW, {"id": task_id})
    assert row is not None
    return row


def cancel(store: Store, tenant: Context, task_id: UUID) -> None:
    """Cancels the task at the row version it is at now, as an operator who just read it."""
    row_version = read(store, tenant, task_id).row_version
    with store.transaction(tenant) as tx:
        cancel_task(tx, task_id, row_version)


# -- cancelling (task 5.1) -----------------------------------------------------------


def test_a_queued_task_is_cancelled_at_once(store: Store, tenant: Context, flow_id: UUID):
    task_id = deliver_task(store, tenant, flow_id)

    cancel(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "cancelled"


def test_a_waiting_task_is_cancelled_at_once(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = deliver_task(store, tenant, flow_id)
    force_task(tenant, task_id, state="waiting", waiting_reason="budget")

    cancel(store, tenant, task_id)

    row = read(store, tenant, task_id)
    assert (row.state, row.waiting_reason) == ("cancelled", None)


def test_a_claimed_task_is_flagged_to_cancel(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    cancel(store, tenant, claimed.id)

    row = read(store, tenant, claimed.id)
    assert (row.state, row.is_cancel_requested) == ("claimed", True)


def test_its_worker_ends_a_flagged_task_as_cancelled(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    cancel(store, tenant, claimed.id)

    with store.transaction(tenant) as tx:
        finish_cancelled(tx, claimed)
        outcomes = tx.fetch_all(Outcome, OUTCOMES, {"task_id": claimed.id})

    assert (read(store, tenant, claimed.id).state, outcomes) == ("cancelled", [Outcome("cancelled")])


def test_a_cancel_is_audited(store: Store, tenant: Context, flow_id: UUID):
    task_id = deliver_task(store, tenant, flow_id)

    cancel(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        audits = tx.fetch_all(Audit, AUDITS, {"row_key": str(task_id)})
    assert audits == [Audit("update", tenant.actor)]


@pytest.mark.parametrize("state", ["done", "failed", "cancelled"])
def test_an_ended_task_is_not_cancelled(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, state: str
):
    task_id = deliver_task(store, tenant, flow_id)
    force_task(tenant, task_id, state=state)
    before = read(store, tenant, task_id)

    with pytest.raises(StateMoveError):
        cancel(store, tenant, task_id)

    assert read(store, tenant, task_id) == before


def test_a_cancel_at_a_version_since_changed_is_refused_as_changed_whatever_the_state_now(
    store: Store, tenant: Context, flow_id: UUID
):
    task_id = deliver_task(store, tenant, flow_id)
    read_at = read(store, tenant, task_id).row_version
    cancel(store, tenant, task_id)  # someone else's cancel, after the page read the task

    with pytest.raises(ChangedBySomeoneElseError), store.transaction(tenant) as tx:
        cancel_task(tx, task_id, read_at)


def test_cancelling_a_task_that_is_not_there_is_refused(store: Store, tenant: Context):
    with pytest.raises(NotFoundError), store.transaction(tenant) as tx:
        cancel_task(tx, new_id(), 1)


# -- an operator's retry (task 5.2) --------------------------------------------------


def a_run(store: Store, tenant: Context, flow_id: UUID, started_by: StartedBy) -> UUID:
    """Adds a run of the flow, started the way `started_by` says, and gives its id."""
    keys: dict[StartedBy, NewRun] = {
        "day": NewRun(flow_id=flow_id, started_by="day", day=date(2026, 12, 2), time_zone="Europe/Paris"),
        "schedule": NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=datetime(2026, 12, 2, tzinfo=UTC)),
    }
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, keys[started_by])
    assert run_id is not None
    return run_id


def failed_task(store: Store, tenant: Context, force_task: ForceTask, task: NewTask) -> UUID:
    """Adds `task` and sets it failed."""
    with store.transaction(tenant) as tx:
        task_id = add_task(tx, task)
    assert task_id is not None
    force_task(tenant, task_id, state="failed")
    return task_id


def retry_by_hand(store: Store, tenant: Context, task_id: UUID) -> None:
    """Retries the task at the row version it is at now, as an operator who just read it."""
    row_version = read(store, tenant, task_id).row_version
    with store.transaction(tenant) as tx:
        retry_task(tx, task_id, row_version)


def failed_deliver_task(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask) -> UUID:
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
    task = NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=delivery_id)
    return failed_task(store, tenant, force_task, task)


def failed_seal_task(
    store: Store, tenant: Context, run_id: UUID, partition_id: UUID, force_task: ForceTask, flow_id: UUID
) -> UUID:
    task = NewTask(kind="seal", flow_id=flow_id, package_version="1.0.0", run_id=run_id, partition_id=partition_id)
    return failed_task(store, tenant, force_task, task)


def test_a_failed_deliver_task_is_requeued(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)

    retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "queued"


def test_a_failed_deliver_task_whose_delivery_has_an_open_task_already_is_refused(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
    task = NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=delivery_id)
    task_id = failed_task(store, tenant, force_task, task)
    with store.transaction(tenant) as tx:  # a retry (the dashboard or the API) gave the delivery a new task
        add_task(tx, task)

    with pytest.raises(StateMoveError, match="the delivery has an open task already"):
        retry_by_hand(store, tenant, task_id)


def test_a_failed_seal_task_of_an_open_days_run_is_requeued(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    run_id = a_run(store, tenant, flow_id, "day")
    force_run(tenant, run_id, state="running")
    task_id = failed_seal_task(store, tenant, run_id, new_partition(tenant), force_task, flow_id)

    retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "queued"


def test_a_failed_seal_task_whose_slice_has_its_next_seal_queued_is_refused(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    run_id = a_run(store, tenant, flow_id, "day")
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    task_id = failed_seal_task(store, tenant, run_id, partition_id, force_task, flow_id)
    with store.transaction(tenant) as tx:  # the slice's next seal, added when this one failed
        add_task(
            tx, NewTask(kind="seal", flow_id=flow_id, package_version="1.0.0", run_id=run_id, partition_id=partition_id)
        )

    with pytest.raises(StateMoveError, match="the slice has its next seal task queued already"):
        retry_by_hand(store, tenant, task_id)


def test_a_failed_event_seal_whose_slice_has_a_comparisons_seal_queued_is_requeued(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """A slice has one open seal task of each kind (newest-version-wins, design decision 5)."""
    run_id = a_run(store, tenant, flow_id, "day")
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    event_seal = NewTask("seal", flow_id, "1.0.0", run_id=run_id, partition_id=partition_id, is_hosted=True)
    task_id = failed_task(store, tenant, force_task, event_seal)
    with store.transaction(tenant) as tx:  # a comparison's seal of the slice
        add_task(tx, replace(event_seal, is_hosted=False))

    retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "queued"


def test_a_failed_seal_whose_slice_has_a_comparison_runs_seal_queued_is_requeued(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
):
    """A slice has one open run seal for its polls and one for its comparisons (ADR 0061 point 3)."""
    run_id = a_run(store, tenant, flow_id, "day")
    force_run(tenant, run_id, state="running")
    partition_id = new_partition(tenant)
    task_id = failed_seal_task(store, tenant, run_id, partition_id, force_task, flow_id)
    with store.transaction(tenant) as tx:  # a comparison run's seal of the slice
        comparison = NewTask("seal", flow_id, "1.0.0", run_id=run_id, partition_id=partition_id, trigger="comparison")
        add_task(tx, comparison)

    retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "queued"


def test_a_retry_by_hand_starts_the_tasks_tries_again(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """The owner's answer 2 on #43 (3-Dec-2026): a retry by hand gives the task its tries afresh."""
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    force_task(tenant, task_id, tries_spent=6)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            TriesSpent,
            "SELECT tries_spent FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row == TriesSpent(0)


@dataclass(frozen=True)
class TriesSpent:
    tries_spent: int


@dataclass(frozen=True)
class Fresh:
    claim_count: int
    is_cancel_requested: bool


def test_a_retry_by_hand_clears_the_claim_count_and_the_cancel_flag(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """Review round 2: a task failed by three lost leases, or failed after a cancel was asked, starts clean."""
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    force_task(tenant, task_id, claim_count=3, is_cancel_requested=True)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Fresh,
            "SELECT claim_count, is_cancel_requested FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row == Fresh(0, False)


@dataclass(frozen=True)
class Crashes:
    host_crash_count: int


def test_a_retry_by_hand_clears_the_host_crash_count(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """Engine-workers decision 4: the crashes are counted afresh, as the tries are."""
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    force_task(tenant, task_id, host_crash_count=3)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Crashes,
            "SELECT host_crash_count FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row == Crashes(0)


@dataclass(frozen=True)
class Rerun:
    sign_in_rerun_used: bool


def test_a_retry_by_hand_gives_the_task_its_rerun_after_a_rejected_token_again(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """oauth2-tokens decision 8: the free rerun's allowance is cleared when an operator retries the task."""
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    force_task(tenant, task_id, sign_in_rerun_used=True)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Rerun,
            "SELECT sign_in_rerun_used FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row == Rerun(False)


@dataclass(frozen=True)
class BudgetWaits:
    budget_waits_without_progress: int


def test_a_retry_by_hand_counts_the_tasks_budget_waits_without_progress_afresh(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """Adversarial round 3, L2-8: else the retry the failure's message advises fails at its first budget wait."""
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    force_task(tenant, task_id, budget_waits_without_progress=3)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            BudgetWaits,
            "SELECT budget_waits_without_progress FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row == BudgetWaits(0)


def test_a_retry_is_audited(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)

    retry_by_hand(store, tenant, task_id)

    with store.transaction(tenant) as tx:
        audits = tx.fetch_all(Audit, AUDITS, {"row_key": str(task_id)})
    assert audits == [Audit("update", tenant.actor)]


@pytest.mark.parametrize("state", ["queued", "claimed", "done", "cancelled"])
def test_a_deliver_task_that_has_not_failed_is_not_retried(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, state: str
):
    task_id = deliver_task(store, tenant, flow_id)
    claim_columns = {"claim_token": new_id(), "lease_ends_at": datetime(2100, 1, 1, tzinfo=UTC)}
    force_task(tenant, task_id, state=state, **(claim_columns if state == "claimed" else {}))
    before = read(store, tenant, task_id)

    with pytest.raises(StateMoveError):
        retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id) == before


@pytest.mark.parametrize("kind", ["plan", "read"])
def test_a_failed_plan_or_read_task_is_not_retried(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, kind: str
):
    run_id = a_run(store, tenant, flow_id, "schedule")
    task = NewTask(kind=kind, flow_id=flow_id, package_version="1.0.0", run_id=run_id)  # pyright: ignore[reportArgumentType]
    task_id = failed_task(store, tenant, force_task, task)

    with pytest.raises(StateMoveError):
        retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "failed"


@pytest.mark.parametrize(
    ("started_by", "run_state"), [("schedule", "running"), ("day", "failed"), ("day", "succeeded")]
)
def test_a_failed_seal_task_of_a_run_other_than_an_open_days_run_is_not_retried(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    force_run: ForceTask,
    new_partition: Callable[[Context], UUID],
    started_by: StartedBy,
    run_state: str,
):
    run_id = a_run(store, tenant, flow_id, started_by)
    task_id = failed_seal_task(store, tenant, run_id, new_partition(tenant), force_task, flow_id)
    force_run(tenant, run_id, state=run_state)  # after its task: a run that has ended takes none

    with pytest.raises(StateMoveError):
        retry_by_hand(store, tenant, task_id)

    assert read(store, tenant, task_id).state == "failed"


def test_a_retry_at_a_version_since_changed_is_refused_as_changed_whatever_the_state_now(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = failed_deliver_task(store, tenant, flow_id, force_task)
    read_at = read(store, tenant, task_id).row_version
    retry_by_hand(store, tenant, task_id)  # someone else's retry, after the page read the task

    with pytest.raises(ChangedBySomeoneElseError), store.transaction(tenant) as tx:
        retry_task(tx, task_id, read_at)

    assert read(store, tenant, task_id).state == "queued"
