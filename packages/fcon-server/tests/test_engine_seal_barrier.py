"""The seal task's barrier (engine-core tasks 7.1 and 7.2; #42 round 3).

A seal task is claimable only once every read of its run has ended, and it is told which of them
are done and whether any failed, so sealing (#35) seals the done ones and decides deletes only
when none failed. Every test starts with no other tenant's task queued.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from fcon_server.engine.barrier import reads_to_seal
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SCHEDULED = datetime(2026, 12, 2, 6, tzinfo=UTC)
SETTINGS = default_settings()
LATER = datetime.now(UTC) + timedelta(hours=1)

# Columns that leave a read open without it being claimable itself.
OPEN = {
    "queued": {"not_before": LATER},
    "claimed": {"state": "claimed", "claim_token": new_id(), "lease_ends_at": LATER},
    "waiting": {"state": "waiting", "waiting_reason": "budget"},
}


def a_run(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    """Adds a queued scheduled run of the flow and gives its id."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=SCHEDULED))
    assert run_id is not None
    return run_id


def task_of(store: Store, tenant: Context, task: NewTask) -> UUID:
    """Adds `task` and gives its id."""
    with store.transaction(tenant) as tx:
        task_id = add_task(tx, task)
    assert task_id is not None
    return task_id


def new_task(kind: TaskKind, flow_id: UUID, run_id: UUID, partition_id: UUID | None = None) -> NewTask:
    return NewTask(kind=kind, flow_id=flow_id, package_version="1.0.0", run_id=run_id, partition_id=partition_id)


@pytest.mark.parametrize("state", OPEN)
def test_a_seal_task_is_not_claimed_while_a_read_of_its_run_is_open(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
    state: str,
):
    run_id = a_run(store, tenant, flow_id)
    partition = new_partition(tenant)
    read = task_of(store, tenant, new_task("read", flow_id, run_id, partition))
    force_task(tenant, read, **OPEN[state])
    task_of(store, tenant, new_task("seal", flow_id, run_id, partition))

    with store.transaction(tenant) as tx:
        assert claim(tx, SETTINGS) is None


@pytest.mark.parametrize("state", ["done", "failed", "cancelled"])
def test_a_seal_task_is_claimed_once_every_read_of_its_run_has_ended(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
    state: str,
):
    run_id = a_run(store, tenant, flow_id)
    partition = new_partition(tenant)
    for ended in ("done", state):
        read = task_of(store, tenant, new_task("read", flow_id, run_id, partition))
        force_task(tenant, read, state=ended)
    seal = task_of(store, tenant, new_task("seal", flow_id, run_id, partition))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)

    assert claimed is not None and claimed.id == seal


def test_a_seal_task_is_claimed_while_a_read_of_another_slice_of_its_run_is_open(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
):
    run_id = a_run(store, tenant, flow_id)
    mine, other = new_partition(tenant), new_partition(tenant)
    force_task(tenant, task_of(store, tenant, new_task("read", flow_id, run_id, mine)), state="done")
    task_of(store, tenant, new_task("read", flow_id, run_id, other))  # still queued
    seal = task_of(store, tenant, new_task("seal", flow_id, run_id, mine))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, kinds=["seal"])

    assert claimed is not None and claimed.id == seal


def claimed_seal(store: Store, tenant: Context, flow_id: UUID, partition_id: UUID, run_id: UUID) -> ClaimedTask:
    """Adds the run's seal task, on `partition_id`, and claims it."""
    seal = task_of(store, tenant, new_task("seal", flow_id, run_id, partition_id))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None and claimed.id == seal
    return claimed


def ended_reads(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, partition_id: UUID, force_task: ForceTask, *states: str
) -> list[UUID]:
    """Adds one read task of the run's slice in each of `states`, and gives their ids."""
    reads: list[UUID] = []
    for state in states:
        read = task_of(store, tenant, new_task("read", flow_id, run_id, partition_id))
        force_task(tenant, read, state=state)
        reads.append(read)
    return reads


def test_a_seal_task_is_told_the_done_reads_of_its_run(
    store: Store,
    tenant: Context,
    new_flow: Callable[[Context], UUID],
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
):
    flow_id, other_flow = new_flow(tenant), new_flow(tenant)
    run_id, other_run = a_run(store, tenant, flow_id), a_run(store, tenant, other_flow)
    partition = new_partition(tenant)
    reads = ended_reads(store, tenant, flow_id, run_id, partition, force_task, "done", "failed", "done", "cancelled")
    ended_reads(store, tenant, other_flow, other_run, partition, force_task, "done")
    claimed = claimed_seal(store, tenant, flow_id, partition, run_id)

    with store.transaction(tenant) as tx:
        told = reads_to_seal(tx, claimed)

    assert told.done == tuple(sorted([reads[0], reads[2]]))


@pytest.mark.parametrize(
    ("states", "is_any_failed"),
    [(("done", "failed"), True), (("done", "cancelled"), False), (("done",), False)],
    ids=["a read failed", "a read cancelled", "every read done"],
)
def test_a_seal_task_is_told_whether_a_read_of_its_run_failed(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
    states: tuple[str, ...],
    is_any_failed: bool,
):
    run_id = a_run(store, tenant, flow_id)
    partition = new_partition(tenant)
    ended_reads(store, tenant, flow_id, run_id, partition, force_task, *states)
    claimed = claimed_seal(store, tenant, flow_id, partition, run_id)

    with store.transaction(tenant) as tx:
        told = reads_to_seal(tx, claimed)

    assert told.is_any_failed is is_any_failed


def test_a_seal_task_is_told_only_the_reads_of_its_own_slice(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_partition: Callable[[Context], UUID],
    force_task: ForceTask,
):
    run_id = a_run(store, tenant, flow_id)
    mine, other = new_partition(tenant), new_partition(tenant)
    (read,) = ended_reads(store, tenant, flow_id, run_id, mine, force_task, "done")
    ended_reads(store, tenant, flow_id, run_id, other, force_task, "failed")
    claimed = claimed_seal(store, tenant, flow_id, mine, run_id)

    with store.transaction(tenant) as tx:
        told = reads_to_seal(tx, claimed)

    assert (told.done, told.is_any_failed) == ((read,), False)
