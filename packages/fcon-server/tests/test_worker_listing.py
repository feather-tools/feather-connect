"""The list of workers (engine-workers, design decisions 5 and 6).

Workers not stopped, those silent for 30 s shown as gone, the waiting work by kind, and the
package versions waiting reads, deliveries and hosted seals need that no live worker hosts.

`fcon workers` prints it; the workers page will show the same. Each test has a tenant of its own.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from database_kit import free_the_scheduler
from server_kit import Ledger, a_catalog, an_order

from fcon_server.engine.leader import Leadership, Scheduling
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.hosting.process import Mode as Isolation
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.worker.heartbeats import Hosted, beat, start_worker, stop_worker
from fcon_server.worker.listing import hosts_unisolated, list_workers

pytestmark = pytest.mark.database

ORDERS_1 = Hosted("orders", "1.0")


def viewer(context: Context) -> Caller:
    return Caller(context, Role.VIEWER)


def _queue(store: Store, context: Context, hosted: Hosted, partition_id: UUID, task: tuple[TaskKind, bool]) -> None:
    """Records the package version with one flow, and queues a run of it with a task of `task`'s kind, hosted or not."""
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {**asdict(hosted), "checksum": "0" * 64})
        entry = {"kind": "flow", "name": f"{hosted.package}.copy-{hosted.version}", "package": hosted.package}
        flow = tx.insert(CATALOG_ENTRY, {**entry, "package_version_id": version["id"], "is_in_code": True})
        flow_id = UUID(str(flow["id"]))
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        kind, is_hosted = task
        add_task(
            tx, NewTask(kind, flow_id, hosted.version, run_id=run_id, partition_id=partition_id, is_hosted=is_hosted)
        )


@pytest.fixture
def queue_read(store: Store, new_partition: Callable[[Context], UUID]) -> Callable[[Context, Hosted], None]:
    """A queuer of reads: each a run of a flow of the package, recorded at that version, with its read task queued."""
    return lambda context, hosted: _queue(store, context, hosted, new_partition(context), ("read", False))


@pytest.fixture
def queue_hosted_seal(store: Store, new_partition: Callable[[Context], UUID]) -> Callable[[Context, Hosted], None]:
    """A queuer of a pushed slice's seals: each a run of a flow of the package, with its hosted seal task queued."""
    return lambda context, hosted: _queue(store, context, hosted, new_partition(context), ("seal", True))


def test_a_started_worker_is_listed_with_what_it_hosts(store: Store, tenant: Context):
    worker_id = start_worker(store, tenant, "0.0.0", (ORDERS_1,))

    [listed] = list_workers(store, viewer(tenant)).workers

    assert (listed.id, listed.code_version, listed.hosts, listed.is_gone) == (worker_id, "0.0.0", (ORDERS_1,), False)
    assert abs(datetime.now(UTC) - listed.last_heard_at) < timedelta(seconds=5)


def test_a_worker_silent_for_over_half_a_minute_is_shown_as_gone(
    store: Store, tenant: Context, force_worker: Callable[..., None]
):
    worker_id = start_worker(store, tenant, "0.0.0", (ORDERS_1,))
    force_worker(tenant, worker_id, last_heard_at=datetime.now(UTC) - timedelta(seconds=31))

    [listed] = list_workers(store, viewer(tenant)).workers

    assert listed.is_gone


def test_a_heartbeat_shows_the_worker_heard_from_now(store: Store, tenant: Context, force_worker: Callable[..., None]):
    worker_id = start_worker(store, tenant, "0.0.0", (ORDERS_1,))
    force_worker(tenant, worker_id, last_heard_at=datetime.now(UTC) - timedelta(seconds=31))

    beat(store, tenant, worker_id)

    [listed] = list_workers(store, viewer(tenant)).workers
    assert not listed.is_gone


def test_a_stopped_worker_is_no_longer_listed(store: Store, tenant: Context):
    worker_id = start_worker(store, tenant, "0.0.0", (ORDERS_1,))

    stop_worker(store, tenant, worker_id)

    assert list_workers(store, viewer(tenant)).workers == ()


def test_a_version_queued_reads_need_and_no_worker_hosts_is_pointed_out(
    store: Store, tenant: Context, queue_read: Callable[[Context, Hosted], None]
):
    queue_read(tenant, ORDERS_1)
    start_worker(store, tenant, "0.0.0", (Hosted("orders", "2.0"),))

    assert list_workers(store, viewer(tenant)).unhosted == (ORDERS_1,)


def test_a_version_a_queued_hosted_seal_needs_and_no_worker_hosts_is_pointed_out(
    store: Store, tenant: Context, queue_hosted_seal: Callable[[Context, Hosted], None]
):
    queue_hosted_seal(tenant, ORDERS_1)
    start_worker(store, tenant, "0.0.0", (Hosted("orders", "2.0"),))

    assert list_workers(store, viewer(tenant)).unhosted == (ORDERS_1,)


def test_the_waiting_work_is_counted_by_kind_all_four_always(
    store: Store, tenant: Context, queue_read: Callable[[Context, Hosted], None]
):
    queue_read(tenant, ORDERS_1)

    assert list_workers(store, viewer(tenant)).waiting == {"plan": 0, "read": 1, "seal": 0, "deliver": 0}


def test_another_tenants_waiting_work_is_not_counted(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], queue_read: Callable[[Context, Hosted], None]
):
    queue_read(new_tenant(), ORDERS_1)

    assert sum(list_workers(store, viewer(tenant)).waiting.values()) == 0


def test_a_version_waiting_deliveries_need_and_no_worker_hosts_is_pointed_out(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}})
    Ledger(store, tenant, dataset_id, routes["warehouse"]).seal(an_order(1))

    listing = list_workers(store, viewer(tenant))

    assert listing.waiting["deliver"] == 1
    assert [each.version for each in listing.unhosted] == ["1.0"]


def test_the_list_says_no_server_schedules_while_none_leads(store: Store, tenant: Context):
    assert list_workers(store, viewer(tenant)).scheduling is None


def test_the_list_names_the_server_scheduling_with_its_term(store: Store, tenant: Context, database_url: str):
    free_the_scheduler(database_url)
    leadership = Leadership(database_url, "host-a:1", FixedClock(datetime(2026, 12, 8, 12, tzinfo=UTC)))
    term = leadership.hold()
    try:
        shown = list_workers(store, viewer(tenant)).scheduling
    finally:
        leadership.step_down()

    assert shown == Scheduling("host-a:1", datetime(2026, 12, 8, 12, tzinfo=UTC), term or 0)


# How each worker runs its package hosts (host-isolation, design decisions 7 and 8).


@dataclass(frozen=True)
class _Reason:
    """An audit record's reason."""

    reason: str | None


def _audit_reason(store: Store, context: Context, worker_id: UUID) -> list[str | None]:
    """The reasons of the worker's row's insert records in the audit log."""
    with store.transaction(context) as tx:
        rows = tx.fetch_all(
            _Reason,
            "SELECT reason FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.worker'"
            " AND action = 'insert' AND row_key = %(row_key)s",
            {"row_key": str(worker_id)},
        )
    return [row.reason for row in rows]


@pytest.mark.parametrize("isolation", ["isolated", "unisolated", "development"])
def test_a_started_worker_is_listed_with_how_it_runs_its_hosts(store: Store, tenant: Context, isolation: Isolation):
    start_worker(store, tenant, "0.0.0", (ORDERS_1,), isolation)

    [listed] = list_workers(store, viewer(tenant)).workers

    assert listed.isolation == isolation


def test_a_worker_started_unisolated_says_why_in_its_rows_audit_record(store: Store, tenant: Context):
    unisolated = start_worker(store, tenant, "0.0.0", (ORDERS_1,), "unisolated")
    isolated = start_worker(store, tenant, "0.0.0", (ORDERS_1,), "isolated")

    assert _audit_reason(store, tenant, unisolated) == ["package hosts run unisolated (FCON_HOSTS_UNISOLATED)"]
    assert _audit_reason(store, tenant, isolated) == [None]


def operator(context: Context) -> Caller:
    return Caller(context, Role.OPERATOR)


def test_an_operator_is_told_when_a_live_worker_runs_its_hosts_unisolated(store: Store, tenant: Context):
    assert not hosts_unisolated(store, operator(tenant))
    start_worker(store, tenant, "0.0.0", (ORDERS_1,), "isolated")
    assert not hosts_unisolated(store, operator(tenant))

    start_worker(store, tenant, "0.0.0", (ORDERS_1,), "unisolated")

    assert hosts_unisolated(store, operator(tenant))


def test_a_worker_gone_or_stopped_unisolated_is_no_longer_told(
    store: Store, tenant: Context, force_worker: Callable[..., None]
):
    gone = start_worker(store, tenant, "0.0.0", (ORDERS_1,), "unisolated")
    force_worker(tenant, gone, last_heard_at=datetime.now(UTC) - timedelta(seconds=31))
    stopped = start_worker(store, tenant, "0.0.0", (ORDERS_1,), "unisolated")
    stop_worker(store, tenant, stopped)

    assert not hosts_unisolated(store, operator(tenant))


def test_another_tenants_unisolated_worker_is_not_told(
    store: Store, tenant: Context, new_tenant: Callable[[], Context]
):
    start_worker(store, new_tenant(), "0.0.0", (ORDERS_1,), "unisolated")

    assert not hosts_unisolated(store, operator(tenant))


def test_a_viewer_may_not_ask_how_workers_run_their_hosts(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        hosts_unisolated(store, viewer(tenant))
