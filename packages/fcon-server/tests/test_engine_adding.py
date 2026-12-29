"""Adding tasks and runs, and the unique indexes that keep each one once (engine-core tasks 1.2 to 1.4, 4.0).

One open task per delivery; one open seal task per partition; the run keys; poll tasks keyed by
flow and interval time (#42 round 3). The engine's own creation of work writes no audit record;
a run started by hand does (decision 3, ADR 0030).
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_seal_task, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = pytest.mark.database

type ForceTask = Callable[..., None]  # the `force_task` and `force_run` fixtures

LATER = datetime.now(UTC) + timedelta(days=1)
OPEN = {
    "queued": {},
    "claimed": {"claim_token": new_id(), "lease_ends_at": LATER},
    "waiting": {"waiting_reason": "budget"},
}


def deliver_task(flow_id: UUID, delivery_id: UUID) -> NewTask:
    return NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=delivery_id)


@pytest.mark.parametrize("state", OPEN)
def test_a_second_open_task_for_a_delivery_goes_in_no_more(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, state: str
):
    with store.transaction(tenant) as tx:
        task = deliver_task(flow_id, a_delivery(tx))
        first = add_task(tx, task)
    assert first is not None
    force_task(tenant, first, state=state, **OPEN[state])

    with store.transaction(tenant) as tx:
        second = add_task(tx, task)

    assert second is None


@pytest.mark.parametrize("state", ["done", "failed", "cancelled"])
def test_a_task_for_a_delivery_whose_task_ended_goes_in(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask, state: str
):
    with store.transaction(tenant) as tx:
        task = deliver_task(flow_id, a_delivery(tx))
        first = add_task(tx, task)
    assert first is not None
    force_task(tenant, first, state=state)

    with store.transaction(tenant) as tx:
        second = add_task(tx, task)

    assert second not in (None, first)


@pytest.fixture
def run_id(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    """A queued scheduled run of the test's flow."""
    with store.transaction(tenant) as tx:
        added = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=LATER))
    assert added is not None
    return added


def seal_task(run_id: UUID, flow_id: UUID, partition_id: UUID) -> NewTask:
    return NewTask(kind="seal", flow_id=flow_id, package_version="1.0.0", run_id=run_id, partition_id=partition_id)


@pytest.mark.parametrize("state", ["queued", "waiting"])
def test_asking_for_a_second_seal_task_for_a_partition_gives_the_open_one(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    run_id: UUID,
    state: str,
    new_partition: Callable[[Context], UUID],
):
    task = seal_task(run_id, flow_id, new_partition(tenant))
    with store.transaction(tenant) as tx:
        first = add_seal_task(tx, task)
    force_task(tenant, first, state=state, **OPEN[state])

    with store.transaction(tenant) as tx:
        second = add_seal_task(tx, task)

    assert second == first


@pytest.mark.parametrize("state", ["claimed", "done", "failed", "cancelled"])
def test_a_seal_task_for_a_partition_whose_seal_task_is_not_queued_or_waiting_goes_in(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    force_task: ForceTask,
    run_id: UUID,
    state: str,
    new_partition: Callable[[Context], UUID],
):
    task = seal_task(run_id, flow_id, new_partition(tenant))
    with store.transaction(tenant) as tx:
        first = add_seal_task(tx, task)
    force_task(tenant, first, state=state, **OPEN.get(state, {}))

    with store.transaction(tenant) as tx:
        second = add_seal_task(tx, task)

    assert second != first


def test_an_event_seal_asked_for_beside_a_queued_comparison_seal_goes_in(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    """A slice has one open seal task of each kind (newest-version-wins, design decision 5)."""
    task = seal_task(run_id, flow_id, new_partition(tenant))
    with store.transaction(tenant) as tx:
        comparison = add_seal_task(tx, task)

    with store.transaction(tenant) as tx:
        event_seal = add_seal_task(tx, replace(task, is_hosted=True))

    assert event_seal != comparison


def test_a_comparisons_seal_asked_for_beside_a_queued_poll_seal_goes_in(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    """A slice has one open run seal for its polls and one for its comparisons (ADR 0061 point 3)."""
    task = seal_task(run_id, flow_id, new_partition(tenant))
    with store.transaction(tenant) as tx:
        poll = add_seal_task(tx, task)

    with store.transaction(tenant) as tx:
        comparison = add_seal_task(tx, replace(task, trigger="comparison"))

    assert comparison != poll


def test_asking_for_a_second_comparisons_seal_gives_the_open_comparisons_seal(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    task = seal_task(run_id, flow_id, new_partition(tenant))
    with store.transaction(tenant) as tx:
        add_seal_task(tx, task)
        comparison = add_seal_task(tx, replace(task, trigger="comparison"))

    with store.transaction(tenant) as tx:
        again = add_seal_task(tx, replace(task, trigger="comparison"))

    assert again == comparison


def test_a_scheduled_comparison_at_a_polls_time_gets_a_run_of_its_own(store: Store, tenant: Context, flow_id: UUID):
    poll = NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=LATER)
    with store.transaction(tenant) as tx:
        add_run(tx, poll)

        assert add_run(tx, replace(poll, is_comparison=True)) is not None


def test_a_comparison_run_is_marked_as_one(store: Store, tenant: Context, flow_id: UUID):
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=LATER, is_comparison=True))
        marked = tx.fetch_one(
            Marked, "SELECT is_comparison FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": run_id}
        )

    assert marked == Marked(is_comparison=True)


@dataclass(frozen=True)
class Marked:
    is_comparison: bool


def add_twice[T](store: Store, tenant: Context, add: Callable[..., T], new: object) -> tuple[T, T]:
    with store.transaction(tenant) as tx:
        first = add(tx, new)
    with store.transaction(tenant) as tx:
        return first, add(tx, new)


@pytest.mark.parametrize(
    "start",
    [
        {"started_by": "schedule", "scheduled_at": LATER},
        {"started_by": "day", "day": LATER.date(), "time_zone": "Europe/Paris"},
        {"started_by": "readiness", "start_key": "2026-11-30"},
        {"started_by": "hand", "start_key": "request-1"},
    ],
    ids=lambda start: start["started_by"],
)
def test_a_second_run_with_the_same_start_creates_nothing(
    store: Store, tenant: Context, flow_id: UUID, start: dict[str, object]
):
    first, second = add_twice(store, tenant, add_run, NewRun(flow_id=flow_id, **start))  # pyright: ignore[reportArgumentType]

    assert first is not None and second is None


@pytest.mark.parametrize(
    "start",
    [
        {"started_by": "schedule", "scheduled_at": LATER + timedelta(hours=1)},
        {"started_by": "day", "day": LATER.date() + timedelta(days=1), "time_zone": "Europe/Paris"},
        {"started_by": "readiness", "start_key": "request-1"},
        {"started_by": "hand", "start_key": "2026-11-30"},
        {"started_by": "backfill"},
    ],
    ids=lambda start: start["started_by"],
)
def test_a_run_with_another_start_goes_in(store: Store, tenant: Context, flow_id: UUID, start: dict[str, object]):
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=LATER))
        add_run(tx, NewRun(flow_id=flow_id, started_by="day", day=LATER.date(), time_zone="Europe/Paris"))
        add_run(tx, NewRun(flow_id=flow_id, started_by="readiness", start_key="2026-11-30"))
        add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key="request-1"))
        add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))

        assert add_run(tx, NewRun(flow_id=flow_id, **start)) is not None  # pyright: ignore[reportArgumentType]


def test_a_second_poll_task_for_a_flow_and_interval_creates_nothing(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID
):
    poll = NewTask(kind="read", flow_id=flow_id, package_version="1.0.0", run_id=run_id, interval_at=LATER)

    first, second = add_twice(store, tenant, add_task, poll)

    assert first is not None and second is None


# -- a run that has ended takes no more tasks (review round 1) -------------------


@pytest.mark.parametrize("state", ["succeeded", "failed", "cancelled"])
def test_a_task_of_a_run_that_has_ended_is_refused(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, force_run: ForceTask, state: str
):
    """A plan that finishes after its run was cancelled adds no reads for workers to run."""
    force_run(tenant, run_id, state=state)
    read = NewTask(kind="read", flow_id=flow_id, package_version="1.0.0", run_id=run_id)

    with pytest.raises(StateMoveError), store.transaction(tenant) as tx:
        add_task(tx, read)


def test_a_deliver_task_of_a_run_that_has_ended_goes_in(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, force_run: ForceTask
):
    """Deliveries don't hold a run open (#42 round 1 fix 3), so they go on after it ends."""
    force_run(tenant, run_id, state="succeeded")
    with store.transaction(tenant) as tx:
        deliver = NewTask(
            kind="deliver", flow_id=flow_id, package_version="1.0.0", run_id=run_id, delivery_id=a_delivery(tx)
        )

        assert add_task(tx, deliver) is not None


# -- the audit record (task 4.0) -------------------------------------------------


@dataclass(frozen=True)
class Count:
    count: int


AUDITS = "SELECT count(*) AS count FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = %(table)s"


def audits(store: Store, tenant: Context, table: str) -> int:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(Count, AUDITS, {"table": table})
    assert row is not None
    return row.count


def test_adding_a_task_writes_no_audit_record(store: Store, tenant: Context, flow_id: UUID):
    with store.transaction(tenant) as tx:
        add_task(tx, deliver_task(flow_id, a_delivery(tx)))

    assert audits(store, tenant, "fcon.task") == 0


@pytest.mark.parametrize(
    "start",
    [
        {"started_by": "schedule", "scheduled_at": LATER},
        {"started_by": "day", "day": LATER.date(), "time_zone": "Europe/Paris"},
        {"started_by": "readiness", "start_key": "2026-11-30"},
        {"started_by": "backfill"},
    ],
    ids=lambda start: start["started_by"],
)
def test_a_run_the_engine_starts_writes_no_audit_record(
    store: Store, tenant: Context, flow_id: UUID, start: dict[str, object]
):
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id=flow_id, **start))  # pyright: ignore[reportArgumentType]

    assert audits(store, tenant, "fcon.run") == 0


def test_a_run_started_by_hand_is_audited(store: Store, tenant: Context, flow_id: UUID):
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key="request-1"))

    assert audits(store, tenant, "fcon.run") == 1


@dataclass(frozen=True)
class Stamps:
    created_at: datetime
    created_by: str
    updated_at: datetime
    updated_by: str
    row_version: int


STAMPS = """
    SELECT created_at, created_by, updated_at, updated_by, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def test_a_task_the_engine_adds_is_created_by_the_contexts_actor_at_the_stores_time(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID
):
    at = datetime.now(UTC).replace(microsecond=0)
    fixed = Store(store_source, FixedClock(at), new_id)
    with fixed.transaction(tenant) as tx:
        task_id = add_task(tx, deliver_task(flow_id, a_delivery(tx)))

    with fixed.transaction(tenant) as tx:
        stamps = tx.fetch_one(Stamps, STAMPS, {"id": task_id})
    assert stamps == Stamps(at, tenant.actor, at, tenant.actor, 1)


# -- a hosted seal, and a task added to start later (events-and-readiness, design decisions 2 and 3) --


@dataclass(frozen=True)
class Hosting:
    is_hosted: bool
    starts_in: timedelta


HOSTING = """
    SELECT is_hosted, not_before - transaction_timestamp() AS starts_in
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def hosting(store: Store, tenant: Context, task: NewTask, add: Callable[..., UUID | None] = add_task) -> Hosting | None:
    """Adds `task` and gives, read in the same transaction, whether it is hosted and how long until it may start."""
    with store.transaction(tenant) as tx:
        task_id = add(tx, task)
        return tx.fetch_one(Hosting, HOSTING, {"id": task_id})


def test_a_task_is_not_hosted_unless_asked(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    found = hosting(store, tenant, seal_task(run_id, flow_id, new_partition(tenant)))

    assert found is not None and not found.is_hosted


def test_a_seal_task_asked_to_be_hosted_is_hosted(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    task = replace(seal_task(run_id, flow_id, new_partition(tenant)), is_hosted=True)

    found = hosting(store, tenant, task, add_seal_task)

    assert found is not None and found.is_hosted


def test_a_task_may_start_at_once_by_the_databases_clock(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    found = hosting(store, tenant, seal_task(run_id, flow_id, new_partition(tenant)))

    assert found is not None and timedelta(0) <= found.starts_in < timedelta(seconds=1)


def test_a_task_with_a_delay_starts_that_long_after_the_databases_clock(
    store: Store, tenant: Context, flow_id: UUID, run_id: UUID, new_partition: Callable[[Context], UUID]
):
    task = replace(seal_task(run_id, flow_id, new_partition(tenant)), delay=timedelta(seconds=2))

    found = hosting(store, tenant, task, add_seal_task)

    assert found is not None and timedelta(seconds=2) <= found.starts_in < timedelta(seconds=3)
