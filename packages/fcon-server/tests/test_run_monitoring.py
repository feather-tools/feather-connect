"""What the dashboard's run pages read (basic-dashboard, design decisions 1 to 5 and 7).

The overview's numbers, the runs paged by key and narrowed, a run's tasks grouped, a task's
attempts and record keys, and the logs the worker kept, paged and narrowed. Each test has a
tenant of its own; another tenant's rows are never seen.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from server_kit import Ledger, a_delivery, an_order

from fcon_server.dashboard import logs, overview, runs, tasks
from fcon_server.dashboard.paging import Key, parse_key
from fcon_server.data.blocks import encode_records
from fcon_server.data.reading import ReadSettings, start_read
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting.session import LogLine
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import HOLD
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.heartbeats import Hosted, start_worker
from fcon_server.worker.log_lines import TaskLogLines

pytestmark = pytest.mark.database

type Force = Callable[..., None]
NOW = datetime.now(UTC)


def viewer(context: Context) -> Caller:
    return Caller(context, Role.VIEWER)


def a_run(store: Store, tenant: Context, flow_id: UUID, force_run: Force, state: str, at: datetime) -> UUID:
    """A run of the flow, started by hand at `at` and moved to `state` a minute later."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key=str(uuid4())))
    assert run_id is not None
    force_run(tenant, run_id, state=state, created_at=at, updated_at=at + timedelta(minutes=1))
    return run_id


def a_task(store: Store, tenant: Context, task: NewTask) -> UUID:
    with store.transaction(tenant) as tx:
        task_id = add_task(tx, task)
    assert task_id is not None
    return task_id


def an_attempt(
    database_url: str, tenant: Context, task_id: UUID, attempt: int, outcome: str, error: str | None
) -> None:
    """An ended attempt of the task, written as the engine writes one."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO fcon.task_attempt (tenant_id, id, task_id, claim_token, attempt, outcome, error_class,"
            " error_message, started_at, ended_at, created_at, created_by)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'system:test')",
            (
                tenant.tenant_id,
                new_id(),
                task_id,
                uuid4(),
                attempt,
                outcome,
                None if error is None else "passing",
                error,
                NOW,
                NOW + timedelta(seconds=attempt),
                NOW,
            ),
        )


def claimed(tenant: Context, task_id: UUID, run_id: UUID | None, kind: str = "read") -> ClaimedTask:
    return ClaimedTask(
        tenant_id=tenant.tenant_id,
        id=task_id,
        kind=kind,
        run_id=run_id,
        flow_id=uuid4(),
        package_version="1.0",
        partition_id=None,
        delivery_id=None,
        interval_at=None,
        claim_token=uuid4(),
        claim_count=1,
        tries_spent=0,
        lease_ends_at=NOW,
        claimed_at=NOW,
    )


def keep(store: Store, tenant: Context, task: ClaimedTask, *lines: tuple[str, str], start: datetime = NOW) -> None:
    """Keeps the lines, each a level and a text, a millisecond apart, through the worker's keeper."""
    kept = [
        LogLine(start + timedelta(milliseconds=number), level, "shop.orders", message)
        for number, (level, message) in enumerate(lines)
    ]
    TaskLogLines(store, tenant, task).keep(kept)


# -- the overview -------------------------------------------------------------------


def test_the_overview_counts_failed_runs_workers_waiting_work_and_holds(
    store: Store,
    tenant: Context,
    new_tenant: Callable[[], Context],
    new_flow: Callable[[Context], UUID],
    force_run: Force,
    force_worker: Force,
) -> None:
    flow_id = new_flow(tenant)
    lately = a_run(store, tenant, flow_id, force_run, "failed", NOW - timedelta(hours=1))
    a_run(store, tenant, flow_id, force_run, "failed", NOW - timedelta(days=2))
    a_run(store, tenant, flow_id, force_run, "succeeded", NOW - timedelta(hours=2))
    run_id = a_run(store, tenant, flow_id, force_run, "running", NOW)
    for _ in range(3):
        a_task(store, tenant, NewTask("read", flow_id, "1.0", run_id=run_id))
    start_worker(store, tenant, "1.0.0", (Hosted("orders", "1.0"),))
    gone = start_worker(store, tenant, "1.0.0", ())
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
        dataset_id = tx.fetch_one(
            Ids,
            "SELECT dataset_id AS id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
        route_id = tx.fetch_one(
            Ids,
            "SELECT route_id AS id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
        assert dataset_id is not None and route_id is not None
        tx.insert(
            HOLD,
            {
                "kind": "delivery",
                "route_id": route_id.id,
                "dataset_id": dataset_id.id,
                "delivery_id": delivery_id,
                "state": "waiting",
            },
        )
    force_worker(tenant, gone, last_heard_at=NOW - timedelta(minutes=5))
    other = new_tenant()
    a_run(store, other, new_flow(other), force_run, "failed", NOW)

    shown = overview.overview(store, viewer(tenant), NOW)

    assert shown.failed_runs == 1
    assert [run.id for run in shown.failed_lately] == [lately]
    assert (shown.workers_alive, shown.workers_all) == (1, 2)
    assert shown.waiting == {"plan": 0, "read": 3, "seal": 0, "deliver": 0}
    assert shown.waiting_total == 3
    assert shown.on_hold == 1


@dataclass(frozen=True)
class Ids:
    """A row's id, read by a test."""

    id: UUID


def test_an_empty_tenant_has_nothing_to_count(store: Store, tenant: Context) -> None:
    shown = overview.overview(store, viewer(tenant), NOW)
    assert (shown.failed_runs, shown.workers_all, shown.waiting_total, shown.on_hold) == (0, 0, 0, 0)


# -- the runs -----------------------------------------------------------------------


def test_the_runs_come_newest_first_a_page_at_a_time(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], force_run: Force
) -> None:
    flow_id = new_flow(tenant)
    made = [a_run(store, tenant, flow_id, force_run, "succeeded", NOW - timedelta(minutes=n)) for n in range(30)]

    first = runs.runs_page(store, viewer(tenant), runs.RunsFilter())
    assert [run.id for run in first.runs] == made[:25]
    assert first.older is not None
    second = runs.runs_page(store, viewer(tenant), runs.RunsFilter(), first.older)
    assert [run.id for run in second.runs] == made[25:]
    assert second.older is None


def test_the_runs_narrow_to_a_flow_and_a_state(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], force_run: Force
) -> None:
    orders, returns = new_flow(tenant), new_flow(tenant)
    a_run(store, tenant, orders, force_run, "succeeded", NOW)
    failed = a_run(store, tenant, orders, force_run, "failed", NOW)
    a_run(store, tenant, returns, force_run, "failed", NOW)
    flow = next(run.flow for run in runs.runs_page(store, viewer(tenant), runs.RunsFilter()).runs if run.id == failed)

    narrowed = runs.runs_page(store, viewer(tenant), runs.RunsFilter(flow, "failed"))

    assert [run.id for run in narrowed.runs] == [failed]
    assert flow in runs.flow_names(store, viewer(tenant))


def test_a_run_takes_until_its_last_move_or_until_now(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], force_run: Force
) -> None:
    flow_id = new_flow(tenant)
    ended = a_run(store, tenant, flow_id, force_run, "succeeded", NOW - timedelta(hours=1))
    running = a_run(store, tenant, flow_id, force_run, "running", NOW - timedelta(hours=1))
    rows = {run.id: run for run in runs.runs_page(store, viewer(tenant), runs.RunsFilter()).runs}
    assert rows[ended].took(NOW) == timedelta(minutes=1)
    assert rows[running].took(NOW) == timedelta(hours=1)
    assert not rows[running].has_ended


# -- a run and a task ------------------------------------------------------------------


@pytest.fixture
def run_of_orders(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], force_run: Force, database_url: str
) -> tuple[UUID, UUID, UUID]:
    """A run whose plan was done at its first try and whose read was retried once, then done; gives the run, plan and read."""
    flow_id = new_flow(tenant)
    run_id = a_run(store, tenant, flow_id, force_run, "running", NOW)
    plan = a_task(store, tenant, NewTask("plan", flow_id, "1.0", run_id=run_id))
    read = a_task(store, tenant, NewTask("read", flow_id, "1.0", run_id=run_id))
    force_run(tenant, run_id, state="succeeded")
    an_attempt(database_url, tenant, plan, 1, "done", None)
    an_attempt(database_url, tenant, read, 1, "retried", "the source timed out")
    an_attempt(database_url, tenant, read, 2, "done", None)
    return run_id, plan, read


def test_a_run_groups_its_tasks_and_shows_a_first_try_plan_as_one_line(
    store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID], force_task: Force
) -> None:
    run_id, plan, read = run_of_orders
    force_task(tenant, plan, state="done")
    detail = runs.run_detail(store, viewer(tenant), run_id)
    assert [group.kind for group in detail.groups] == ["plan", "read"]
    [plan_row] = detail.groups[0].tasks
    [read_row] = detail.groups[1].tasks
    assert plan_row.is_one_line
    assert (read_row.id, read_row.tries, read_row.error, read_row.last_outcome) == (
        read,
        2,
        "the source timed out",
        "done",
    )
    assert not read_row.is_one_line
    assert detail.run.code_version == "1.0"


def test_a_task_shows_its_attempts_in_order(
    store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID]
) -> None:
    run_id, _, read = run_of_orders
    detail = tasks.task_detail(store, viewer(tenant), run_id, read)
    assert [(each.attempt, each.outcome, each.error_message) for each in detail.attempts] == [
        (1, "retried", "the source timed out"),
        (2, "done", None),
    ]
    assert detail.attempts[1].took == timedelta(seconds=2)


def test_a_task_of_another_run_or_tenant_is_not_found(
    store: Store,
    tenant: Context,
    new_tenant: Callable[[], Context],
    run_of_orders: tuple[UUID, UUID, UUID],
    new_flow: Callable[[Context], UUID],
    force_run: Force,
) -> None:
    run_id, _, read = run_of_orders
    elsewhere = a_run(store, tenant, new_flow(tenant), force_run, "succeeded", NOW)
    with pytest.raises(NotFoundError):
        tasks.task_detail(store, viewer(tenant), elsewhere, read)
    with pytest.raises(NotFoundError):
        tasks.record_keys(store, viewer(tenant), elsewhere, read, tasks.Position(0, 0))
    with pytest.raises(NotFoundError):
        tasks.task_detail(store, viewer(tenant), run_id, uuid4())
    other = new_tenant()
    with pytest.raises(NotFoundError):
        runs.run_detail(store, viewer(other), run_id)
    with pytest.raises(NotFoundError):
        logs.run_log(store, viewer(other), run_id)
    with pytest.raises(NotFoundError):
        tasks.task_detail(store, viewer(other), run_id, read)
    assert runs.runs_page(store, viewer(other), runs.RunsFilter()).runs == ()


# -- record keys -------------------------------------------------------------------------


def test_a_read_shows_the_keys_it_read_a_page_at_a_time(
    store: Store, tenant: Context, warehouse: Ledger, new_flow: Callable[[Context], UUID], force_run: Force
) -> None:
    run_id = a_run(store, tenant, new_flow(tenant), force_run, "running", NOW)
    read = a_task(store, tenant, NewTask("read", new_flow(tenant), "1.0", run_id=run_id))
    reading = start_read(store, tenant, warehouse.dataset, None, ReadSettings(block_size=7), read_id=read)
    reading.add([an_order(number) for number in range(1, 61)])

    first = tasks.record_keys(store, viewer(tenant), run_id, read, tasks.Position(0, 0))
    assert first.keys == tuple(str(number) for number in range(1, 51))
    assert first.next is not None
    second = tasks.record_keys(store, viewer(tenant), run_id, read, first.next)
    assert second.keys == tuple(str(number) for number in range(51, 61))
    assert second.next is None


def test_a_complete_read_shows_every_key_it_read_unchanged_ones_too(
    store: Store, tenant: Context, warehouse: Ledger, new_flow: Callable[[Context], UUID], force_run: Force
) -> None:
    day = [{"day": "2026-10-18"}]
    warehouse.read_in(an_order(1), an_order(2), slices=day)  # order 2 comes again unchanged
    run_id = a_run(store, tenant, new_flow(tenant), force_run, "running", NOW)
    read = a_task(store, tenant, NewTask("read", new_flow(tenant), "1.0", run_id=run_id))
    reading = start_read(store, tenant, warehouse.dataset, day, ReadSettings(), read_id=read)
    reading.add([an_order(1, amount="11.00"), an_order(2)])
    reading.seal()

    shown = tasks.record_keys(store, viewer(tenant), run_id, read, tasks.Position(0, 0))

    assert sorted(shown.keys) == ["1", "2"]


def test_a_delivery_shows_the_keys_it_sent(
    store: Store,
    tenant: Context,
    warehouse: Ledger,
    new_flow: Callable[[Context], UUID],
    force_run: Force,
    force_task: Force,
    database_url: str,
) -> None:
    delivery_id = warehouse.seal(an_order(1), an_order(2), an_order(3))
    warehouse.apply(delivery_id)
    run_id = a_run(store, tenant, new_flow(tenant), force_run, "running", NOW)
    with store.transaction(tenant) as tx:  # the delivery's own task, made as it started, put in the run
        found = tx.fetch_one(
            Ids,
            "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s",
            {"delivery_id": delivery_id},
        )
    assert found is not None
    deliver = found.id
    force_task(tenant, deliver, run_id=run_id)
    with psycopg.connect(database_url) as connection:  # a block whose changes were all held back: no answer
        connection.execute(
            "INSERT INTO fcon.delivery_answer (tenant_id, id, created_at, created_by, attempt_id, delivery_id,"
            " block_number, row_count, data) SELECT tenant_id, %s, %s, 'system:test', attempt_id, delivery_id, 99, 0, %s"
            " FROM fcon.delivery_answer WHERE tenant_id = %s AND delivery_id = %s LIMIT 1",
            (new_id(), NOW, encode_records([]), tenant.tenant_id, delivery_id),
        )

    shown = tasks.record_keys(store, viewer(tenant), run_id, deliver, tasks.Position(0, 0))
    assert sorted(shown.keys) == ["1", "2", "3"]
    detail = runs.run_detail(store, viewer(tenant), run_id)
    [deliver_row] = detail.groups[0].tasks
    assert deliver_row.route is not None and deliver_row.route.endswith(".warehouse")


def test_a_plan_has_no_keys(store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID]) -> None:
    run_id, plan, _ = run_of_orders
    assert tasks.record_keys(store, viewer(tenant), run_id, plan, tasks.Position(0, 0)) == tasks.KeysPage((), None)


def test_a_position_reads_back_or_starts_at_the_first_key() -> None:
    assert tasks.parse_position(tasks.Position(3, 14).text()) == tasks.Position(3, 14)
    assert tasks.parse_position("x.1") == tasks.Position(0, 0)
    assert tasks.parse_position(None) == tasks.Position(0, 0)
    assert tasks.parse_position("\u00b2.0") == tasks.Position(0, 0)
    assert tasks.parse_position("9" * 30 + ".0") == tasks.Position(0, 0)


# -- logs ----------------------------------------------------------------------------------


def test_a_run_log_lists_every_task_s_lines_in_order_and_narrows_to_problems(
    store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID]
) -> None:
    run_id, plan, read = run_of_orders
    keep(store, tenant, claimed(tenant, read, run_id), ("INFO", "reading page 1"), ("WARNING", "page 2 was slow"))
    keep(
        store,
        tenant,
        claimed(tenant, plan, run_id, "plan"),
        ("ERROR", "planned late"),
        start=NOW + timedelta(seconds=1),
    )

    whole = logs.run_log(store, viewer(tenant), run_id)
    assert [(line.message, line.task_id) for line in whole.page.lines] == [
        ("reading page 1", read),
        ("page 2 was slow", read),
        ("planned late", plan),
    ]
    assert whole.page.lines[0].attempt == 3  # the read ended two attempts before
    problems = logs.run_log(store, viewer(tenant), run_id, problems_only=True)
    assert [line.message for line in problems.page.lines] == ["page 2 was slow", "planned late"]
    assert all(line.is_problem for line in problems.page.lines)
    assert [line.message for line in logs.task_log(store, viewer(tenant), run_id, plan).lines] == ["planned late"]


def test_a_retry_s_lines_name_its_attempt(
    store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID]
) -> None:
    run_id, plan, _ = run_of_orders  # the plan has one ended attempt: the next is its second
    keep(store, tenant, claimed(tenant, plan, run_id, "plan"), ("INFO", "planning again"))
    [line] = logs.task_log(store, viewer(tenant), run_id, plan).lines
    assert line.attempt == 2


def test_a_long_log_comes_a_page_at_a_time(
    store: Store, tenant: Context, run_of_orders: tuple[UUID, UUID, UUID]
) -> None:
    run_id, _, read = run_of_orders
    keep(store, tenant, claimed(tenant, read, run_id), *(("INFO", f"line {n:03}") for n in range(150)))
    first = logs.run_log(store, viewer(tenant), run_id)
    assert len(first.page.lines) == logs.LOG_PAGE
    assert first.page.following is not None
    second = logs.run_log(store, viewer(tenant), run_id, first.page.following)
    seen = [line.message for line in (*first.page.lines, *second.page.lines)]
    assert seen == [f"line {n:03}" for n in range(150)]
    assert second.page.following is None
    task_page = logs.task_log(store, viewer(tenant), run_id, read, first.page.following)
    assert len(task_page.lines) == 50


def test_a_deliver_task_outside_a_run_keeps_its_lines(store: Store, tenant: Context, flow_id: UUID) -> None:
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
    deliver = a_task(store, tenant, NewTask("deliver", flow_id, "1.0", delivery_id=delivery_id))
    keep(store, tenant, replace(claimed(tenant, deliver, None), kind="deliver"), ("INFO", "sent 3 orders"))
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Ids,
            "SELECT task_id AS id FROM fcon.task_log_line WHERE tenant_id = %(tenant_id)s AND run_id IS NULL"
            " AND task_id = %(task_id)s",
            {"task_id": deliver},
        )
    assert found is not None


def test_a_key_reads_back_or_is_none() -> None:
    key = Key(NOW, uuid4())
    assert parse_key(key.text()) == key
    assert parse_key(None) is None
    assert parse_key("yesterday~nobody") is None
    assert parse_key(f"2026-12-14T09:00:00~{uuid4()}") is None  # no time zone
