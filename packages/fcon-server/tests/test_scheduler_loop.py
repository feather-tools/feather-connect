"""The scheduler's loop (scheduler design decision 7): lead or follow, tick, sweep every 30 seconds, never stop on an error.

Each step is driven by hand with a timer the test moves; one test runs the loop on its thread.
Each test's leaderships step down at its end, so the next test finds the lock free.
"""

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from database_kit import free_the_scheduler
from fastapi.testclient import TestClient
from psycopg import conninfo
from psycopg.types.json import Jsonb

from fcon_server.app import build_app, create_app
from fcon_server.engine.leader import Leadership, scheduling
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.scheduler_loop import SWEEP_EVERY_S, SchedulerLoop
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import (
    CATALOG_DEFINITION,
    CATALOG_ENTRY,
    OPERATOR_SETTING,
    PACKAGE_VERSION,
    READINESS_PERIOD,
)
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
DAY = datetime(2026, 12, 7, tzinfo=UTC)
LOOP = Context(tenant_id="default", actor="system:scheduler", request_id="test-loop")


class Timer:
    """A monotonic timer the test moves."""

    def __init__(self) -> None:
        self.at = 1000.0

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def leaderships(database_url: str) -> Iterator[Callable[[str], Leadership]]:
    """A maker of leaderships, each stepped down at the end; the lease is ended before and after, as its running out does."""
    made: list[Leadership] = []
    free_the_scheduler(database_url)

    def make(server: str) -> Leadership:
        leadership = Leadership(database_url, server, SystemClock())
        made.append(leadership)
        return leadership

    yield make
    for leadership in made:
        leadership.step_down()
    free_the_scheduler(database_url)


@pytest.fixture
def switched_on(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], database_url: str
) -> Iterator[UUID]:
    """A flow of the test's tenant on `* * * * *`, switched on; out of the code when the test ends."""
    flow_id = new_flow(tenant)
    with store.transaction(tenant) as tx:
        for setting, value in {"schedule": "* * * * *", "on": "on"}.items():
            tx.insert(OPERATOR_SETTING, {"entry_id": flow_id, "setting": setting, "value": value})
    yield flow_id
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [flow_id])


def scheduled_runs(database_url: str, flow_id: UUID) -> int:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT count(*) FROM fcon.run WHERE flow_id = %s AND started_by = 'schedule'", [flow_id]
        ).fetchone()
    assert row is not None
    return int(row[0])


def an_expired_lease(store: Store, tenant: Context, flow_id: UUID, database_url: str) -> UUID:
    """A plan task claimed, whose lease ended a minute ago, as a worker that died leaves it."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key=f"key-{new_id()}"))
        assert run_id is not None
        task_id = add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
    expire(database_url, task_id)
    assert task_id is not None
    return task_id


def expire(database_url: str, task_id: UUID | None) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.task SET state = 'claimed', claim_token = %s, claim_count = 1,"
            " lease_ends_at = statement_timestamp() - interval '1 minute' WHERE id = %s",
            [new_id(), task_id],
        )


def task_state(database_url: str, task_id: UUID) -> str:
    with psycopg.connect(database_url) as connection:
        row = connection.execute("SELECT state FROM fcon.task WHERE id = %s", [task_id]).fetchone()
    assert row is not None
    return str(row[0])


def test_a_leader_ticks(store: Store, leaderships: Callable[[str], Leadership], switched_on: UUID, database_url: str):
    SchedulerLoop(store, leaderships("host-a:1"), LOOP).step()

    assert scheduled_runs(database_url, switched_on) == 1


def test_a_follower_does_nothing(
    store: Store, leaderships: Callable[[str], Leadership], switched_on: UUID, database_url: str
):
    leaderships("host-a:1").hold()

    SchedulerLoop(store, leaderships("host-b:2"), LOOP).step()

    assert scheduled_runs(database_url, switched_on) == 0


def test_the_leader_sweeps_at_its_first_step(
    store: Store, tenant: Context, flow_id: UUID, leaderships: Callable[[str], Leadership], database_url: str
):
    task_id = an_expired_lease(store, tenant, flow_id, database_url)

    SchedulerLoop(store, leaderships("host-a:1"), LOOP, timer=Timer()).step()

    assert task_state(database_url, task_id) == "queued"


def test_the_leader_sweeps_again_only_after_30_seconds(
    store: Store, tenant: Context, flow_id: UUID, leaderships: Callable[[str], Leadership], database_url: str
):
    timer = Timer()
    loop = SchedulerLoop(store, leaderships("host-a:1"), LOOP, timer=timer)
    task_id = an_expired_lease(store, tenant, flow_id, database_url)
    loop.step()
    expire(database_url, task_id)

    timer.at += SWEEP_EVERY_S - 1
    loop.step()
    still_claimed = task_state(database_url, task_id)
    timer.at += 1
    loop.step()

    assert (still_claimed, task_state(database_url, task_id)) == ("claimed", "queued")


def a_due_budget_wait(store: Store, tenant: Context, flow_id: UUID, database_url: str) -> UUID:
    """A plan task waiting for the budget shop-api, whose full window ended a second ago."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key=f"key-{new_id()}"))
        assert run_id is not None
        task_id = add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
    assert task_id is not None
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.task SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = 'shop-api',"
            " not_before = statement_timestamp() - interval '1 second' WHERE id = %s",
            [task_id],
        )
    return task_id


def test_a_leader_wakes_the_budget_waiters_whose_window_ended_at_every_tick(
    store: Store, tenant: Context, flow_id: UUID, leaderships: Callable[[str], Leadership], database_url: str
):
    timer = Timer()
    loop = SchedulerLoop(store, leaderships("host-a:1"), LOOP, timer=timer)
    loop.step()
    task_id = a_due_budget_wait(store, tenant, flow_id, database_url)

    timer.at += 1
    loop.step()

    assert task_state(database_url, task_id) == "queued"


def test_a_leader_whose_term_has_passed_steps_down(
    store: Store,
    leaderships: Callable[[str], Leadership],
    switched_on: UUID,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
):
    leadership = leaderships("host-a:1")
    term = leadership.hold()
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("UPDATE fcon.scheduler_leader SET term = term + 1")

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        SchedulerLoop(store, leadership, LOOP).step()

    assert f"term {term} lost by host-a:1" in caplog.text
    assert leadership.hold() is None  # the other server's lease lasts
    free_the_scheduler(database_url)
    assert leadership.hold() == (term or 0) + 2


class Frozen(Leadership):
    """A leader that froze just after renewing: it goes on with the term it had."""

    def __init__(self, leadership: Leadership, term: int) -> None:
        self._leadership, self._frozen_term = leadership, term

    def hold(self) -> int | None:
        return self._frozen_term

    def step_down(self) -> None:
        self._leadership.step_down()


def test_a_leader_that_finds_its_term_passed_as_it_decides_steps_down(
    store: Store, leaderships: Callable[[str], Leadership], switched_on: UUID, database_url: str
):
    leadership = leaderships("host-a:1")
    term = leadership.hold()
    assert term is not None
    with psycopg.connect(database_url, autocommit=True) as connection:  # its lease ran out meanwhile
        connection.execute("UPDATE fcon.scheduler_leader SET lease_ends_at = statement_timestamp()")

    SchedulerLoop(store, Frozen(leadership, term), LOOP).step()

    assert leaderships("host-b:2").hold() == term + 1


def test_a_leader_checks_readiness(
    store: Store, tenant: Context, leaderships: Callable[[str], Leadership], database_url: str
):
    """A period row of a flow that waits, made by an operator's close, is checked on the leader's step."""
    package = f"shop-{new_id().hex[:6]}"
    with store.transaction(tenant) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
        values = {"kind": "flow", "name": f"{package}.report", "package": package, "package_version_id": version["id"]}
        flow = tx.insert(CATALOG_ENTRY, values | {"is_in_code": True})
        ready = {"datasets": [{"dataset": "elsewhere.orders", "route": None}], "period": "day", "time_zone": "UTC"}
        definition = {"name": f"{package}.report", "dataset": "elsewhere.orders", "ready": ready}
        entry = {"package_version_id": version["id"], "entry_id": flow["id"], "name": f"{package}.report"}
        tx.insert(CATALOG_DEFINITION, entry | {"definition": Jsonb(definition)})
        tx.insert(READINESS_PERIOD, {"flow_id": flow["id"], "starts_at": DAY, "ends_at": DAY + timedelta(days=1),
                                     "state": "waiting"})  # fmt: skip

    try:
        SchedulerLoop(store, leaderships("host-a:1"), LOOP).step()
    finally:
        with psycopg.connect(database_url) as connection:
            connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [flow["id"]])

    with psycopg.connect(database_url) as connection:
        row = connection.execute("SELECT waiting_for FROM fcon.readiness_period WHERE flow_id = %s", [flow["id"]])
        assert row.fetchone() == (["elsewhere.orders", "flow switched off"],)


class Broken:
    """Connections that cannot be had: a bug, not the store's error."""

    def connection(self) -> AbstractContextManager[psycopg.Connection[tuple[object, ...]]]:
        raise RuntimeError("a bug in the connections")


def test_an_error_that_is_not_the_stores_is_logged_and_the_loop_goes_on(
    leaderships: Callable[[str], Leadership], caplog: pytest.LogCaptureFixture
):
    loop = SchedulerLoop(Store(Broken(), SystemClock(), new_id), leaderships("host-a:1"), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        loop.step()
        loop.step()

    assert caplog.text.count("the scheduler's tick failed; it goes on at the next tick") == 2


def test_the_readiness_check_fails_alone_and_the_loop_goes_on(
    leaderships: Callable[[str], Leadership], caplog: pytest.LogCaptureFixture
):
    loop = SchedulerLoop(Store(Broken(), SystemClock(), new_id), leaderships("host-a:1"), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        loop.step()
        loop.step()

    assert caplog.text.count("the readiness check failed; it goes on at the next tick") == 2


def test_the_budget_wake_fails_alone_and_the_loop_goes_on(
    leaderships: Callable[[str], Leadership], caplog: pytest.LogCaptureFixture
):
    loop = SchedulerLoop(Store(Broken(), SystemClock(), new_id), leaderships("host-a:1"), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        loop.step()
        loop.step()

    assert caplog.text.count("the budget wake failed; it goes on at the next tick") == 2


def wait_until(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def server_scheduling(store: Store, tenant: Context) -> str | None:
    with store.transaction(tenant) as tx:
        found = scheduling(tx)
    return None if found is None else found.server


def test_the_loop_on_its_thread_leads_until_stopped_then_frees_the_lock(
    store: Store, tenant: Context, leaderships: Callable[[str], Leadership], database_url: str
):
    loop = SchedulerLoop(store, Leadership(database_url, "host-a:1", SystemClock()), LOOP, tick_every_s=0.05)

    loop.start()
    led = wait_until(lambda: server_scheduling(store, tenant) == "host-a:1")
    loop.stop()

    assert led
    assert not loop.running()
    assert leaderships("host-b:2").hold() is not None


def test_an_app_built_by_default_starts_no_scheduler(database_url: str, store: Store, tenant: Context):
    app = build_app(database_url, keys=KEYS, pool_size=1)

    with TestClient(app):
        assert app.state.scheduler is None
        assert server_scheduling(store, tenant) is None


def test_an_app_asked_to_schedule_leads_while_it_runs(database_url: str, store: Store, tenant: Context):
    with TestClient(create_app(database_url, keys=KEYS, pool_size=1, scheduler=True)):
        led = wait_until(lambda: server_scheduling(store, tenant) is not None)
    stopped = wait_until(lambda: server_scheduling(store, tenant) is None)

    assert (led, stopped) == (True, True)


def test_a_loop_never_started_stops_at_once(store: Store, leaderships: Callable[[str], Leadership]):
    loop = SchedulerLoop(store, leaderships("host-a:1"), LOOP)

    loop.stop()

    assert not loop.running()


def test_each_sweeper_job_runs_whatever_the_tick_and_the_other_jobs_did(
    leaderships: Callable[[str], Leadership], caplog: pytest.LogCaptureFixture
):
    loop = SchedulerLoop(Store(Broken(), SystemClock(), new_id), leaderships("host-a:1"), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        loop.step()

    failed = [record.getMessage() for record in caplog.records if "sweeper's job" in record.getMessage()]
    assert failed == [
        f"the sweeper's job {job} failed; it runs again in 30 s"
        for job in (
            "reclaim_expired_leases",
            "catch_missed_wakes",
            "wake_missed_deliveries",
            "close_ended_day_runs",
            "add_missing_seal_tasks",
            "set_aside_orphaned_children",
            "remove_incomplete_uploads",
            "finish_answered_installs",
        )
    ]


class BrokenClock:
    """A clock with a bug: every reading fails."""

    def now(self) -> datetime:
        raise RuntimeError("a bug in the clock")


def test_a_step_that_fails_unexpectedly_frees_the_lock_and_the_loop_goes_on(
    store: Store, leaderships: Callable[[str], Leadership], database_url: str, caplog: pytest.LogCaptureFixture
):
    """Taking over reads the clock after getting the lock: the bug leaves the lock held, unless the loop steps down."""
    loop = SchedulerLoop(store, Leadership(database_url, "host-a:1", BrokenClock()), LOOP, tick_every_s=0.05)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        loop.start()
        failed_twice = wait_until(lambda: caplog.text.count("the scheduler's step failed") >= 2)
        still_running = loop.running()
        loop.stop()

    assert (failed_twice, still_running) == (True, True)
    assert leaderships("host-b:2").hold() is not None


class Following(Leadership):
    """A server that never gets the scheduler's turn, whatever the row says."""

    def hold(self) -> int | None:
        return None


def test_nothing_scheduled_for_minutes_is_said_once_as_an_error_while_it_lasts(
    store: Store, leaderships: Callable[[str], Leadership], database_url: str, caplog: pytest.LogCaptureFixture
):
    leaderships("host-a:1").hold()
    with psycopg.connect(database_url, autocommit=True) as connection:  # its server froze 4 minutes ago
        connection.execute(
            "UPDATE fcon.scheduler_leader SET lease_ends_at = statement_timestamp() - interval '4 minutes'"
        )
    follower = SchedulerLoop(store, Following(database_url, "host-b:2", SystemClock()), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        follower.step()
        follower.step()

    said = [record.getMessage() for record in caplog.records if "nothing has been scheduled" in record.getMessage()]
    assert len(said) == 1
    assert "docs/runbook.md, Nothing is scheduled" in said[0]


def test_nothing_is_said_while_a_server_schedules(
    store: Store, leaderships: Callable[[str], Leadership], database_url: str, caplog: pytest.LogCaptureFixture
):
    leaderships("host-a:1").hold()
    follower = SchedulerLoop(store, Following(database_url, "host-b:2", SystemClock()), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        follower.step()

    assert "nothing has been scheduled" not in caplog.text


def test_a_follower_that_cannot_reach_the_database_says_nothing_of_the_schedule(
    leaderships: Callable[[str], Leadership], database_url: str, caplog: pytest.LogCaptureFixture
):
    missing = conninfo.make_conninfo(database_url, dbname="fcon_no_such_database")
    unreachable = Store(OneConnectionEach(missing, "fcon-test"), SystemClock(), new_id)
    follower = SchedulerLoop(unreachable, Following(database_url, "host-b:2", SystemClock()), LOOP)

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        follower.step()

    assert "nothing has been scheduled" not in caplog.text
