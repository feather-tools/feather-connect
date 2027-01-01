"""The scheduler's tick (scheduler design decisions 4 to 6): schedule entries, where a timetable resumes, each start decided.

The tick reads every tenant's scheduled flows, so each test's flows leave the code when it ends,
for the next test's tick to leave them alone. The store's clock is fixed: "late" and the first
look back are by the application's clock.
"""

import logging
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest
from database_kit import free_the_scheduler
from psycopg.types.json import Jsonb

from fcon_server.engine.leader import Leadership, LostLeadershipError
from fcon_server.engine.runs import NewRun, add_run, begin_run, start_run
from fcon_server.engine.scheduler import ScheduleEntry, scheduled_entries, tick
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, OPERATOR_SETTING
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = pytest.mark.database

NOW = datetime(2026, 12, 8, 12, 0, 30, tzinfo=UTC)


def at(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2026-12-08T{hhmm}:00+00:00")


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def timed_store(store_source: ConnectionSource, clock: FixedClock) -> Store:
    """The store on the session's database, its clock fixed at `NOW`."""
    return Store(store_source, clock, new_id)


@pytest.fixture
def term(database_url: str, clock: FixedClock) -> Iterator[int]:
    """The term of a leadership this test holds, stepped down at its end."""
    free_the_scheduler(database_url)
    leadership = Leadership(database_url, "test-tick:1", clock)
    held = leadership.hold()
    assert held is not None
    yield held
    leadership.step_down()


@pytest.fixture
def scheduler(tenant: Context) -> Context:
    return Context(tenant_id="default", actor="system:scheduler", request_id="test-tick")


type ScheduledFlow = Callable[..., UUID]


@pytest.fixture
def scheduled_flow(
    store: Store, tenant: Context, new_flow: Callable[[Context], UUID], database_url: str
) -> Iterator[ScheduledFlow]:
    """A maker of flows of the test's tenant with the operator's settings given, switched on unless said otherwise.

    Each leaves the code when the test ends.
    """
    made: list[UUID] = []

    def make(schedule: str = "* * * * *", **settings: str) -> UUID:
        flow_id = new_flow(tenant)
        made.append(flow_id)
        chosen = {
            "schedule": schedule,
            "on": "on",
            **{name.replace("_", "-"): value for name, value in settings.items()},
        }
        with store.transaction(tenant) as tx:
            for setting, value in chosen.items():
                tx.insert(OPERATOR_SETTING, {"entry_id": flow_id, "setting": setting, "value": value})
        return flow_id

    yield make
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = ANY(%s)", [made])


@dataclass(frozen=True)
class Shown:
    """A scheduled run as a test reads it: its time, state, reason, and its plan task's state."""

    at: str
    state: str
    reason: str | None
    plan: str | None


def runs_of(database_url: str, flow_id: UUID) -> list[Shown]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT run.scheduled_at, run.state, run.skip_reason, plan.state FROM fcon.run AS run"
            " LEFT JOIN fcon.task AS plan ON plan.tenant_id = run.tenant_id AND plan.run_id = run.id AND plan.kind = 'plan'"
            " WHERE run.flow_id = %s AND run.started_by = 'schedule' ORDER BY run.scheduled_at",
            [flow_id],
        ).fetchall()
    return [Shown(f"{when:%H:%M}", state, reason, plan) for when, state, reason, plan in rows]


def made_before(store: Store, tenant: Context, flow_id: UUID, when: str, *, skipped: bool = False) -> UUID:
    """A scheduled run of the flow at `when`, queued with its plan task, or skipped."""
    with store.transaction(tenant) as tx:
        run = NewRun(flow_id, "schedule", scheduled_at=at(when), skip_reason="paused" if skipped else None)
        run_id = add_run(tx, run)
        assert run_id is not None
        if not skipped:
            add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
    return run_id


def entries_of(timed_store: Store, scheduler: Context, tenant: Context) -> list[ScheduleEntry]:
    with timed_store.transaction(scheduler) as tx:
        return [entry for entry in scheduled_entries(tx) if entry.tenant_id == tenant.tenant_id]


# -- schedule entries ---------------------------------------------------------------------------


def test_a_flow_the_operator_schedules_is_an_entry_with_its_tenant_and_package_version(
    timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("0 6 * * *")

    (entry,) = entries_of(timed_store, scheduler, tenant)

    assert (entry.flow_id, entry.package_version, entry.setting("schedule")) == (flow_id, "1.0", "0 6 * * *")


def test_the_codes_schedule_makes_an_entry_with_the_operators_settings_over_the_codes(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("none", overlap="queue")
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.operator_setting SET value = NULL"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s AND setting = 'schedule'",
            {"id": flow_id},
        )
        version = tx.fetch_one(
            VersionId,
            "SELECT package_version_id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow_id},
        )
        assert version is not None
        tx.insert(
            CATALOG_DEFINITION,
            {
                "package_version_id": version.package_version_id,
                "entry_id": flow_id,
                "name": "flows.daily",
                "definition": Jsonb({"settings": {"schedule": "every 15m", "overlap": "cancel"}}),
            },
        )

    (entry,) = entries_of(timed_store, scheduler, tenant)

    assert (entry.setting("schedule"), entry.setting("overlap")) == ("every 15m", "queue")


@dataclass(frozen=True)
class VersionId:
    package_version_id: UUID


def test_an_operators_none_takes_a_flow_off_the_timetable(
    timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    scheduled_flow("none")

    assert entries_of(timed_store, scheduler, tenant) == []


def test_a_flow_no_longer_in_the_code_is_no_entry(
    timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow()
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [flow_id])

    assert entries_of(timed_store, scheduler, tenant) == []


def test_a_setting_neither_gives_is_the_products_default(
    timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    scheduled_flow()

    (entry,) = entries_of(timed_store, scheduler, tenant)

    assert entry.setting("catch-up") == "latest"


# -- the tick -------------------------------------------------------------------------------------


def test_a_flow_with_no_scheduled_run_yet_starts_from_a_minute_ago(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow()

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "queued", None, "queued")]


def test_the_timetable_resumes_after_the_flows_latest_scheduled_run(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(catch_up="none")
    made_before(store, tenant, flow_id, "11:57", skipped=True)

    tick(timed_store, scheduler, term)

    assert [(run.at, run.reason) for run in runs_of(database_url, flow_id)] == [
        ("11:57", "paused"),
        ("11:58", "missed while down"),
        ("11:59", "missed while down"),
        ("12:00", None),
    ]


def test_a_second_tick_at_the_same_time_makes_nothing_more(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow()
    tick(timed_store, scheduler, term)

    tick(timed_store, scheduler, term)

    assert len(runs_of(database_url, flow_id)) == 1


def test_a_start_of_a_flow_switched_off_is_skipped(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow(on="off")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "skipped", "flow switched off", None)]


def test_a_start_before_a_pause_ends_is_skipped(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow(paused_until="2026-12-08T12:00:01+00:00")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "skipped", "paused", None)]


def test_a_start_once_a_pause_has_ended_runs(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow(paused_until="2026-12-08T12:00:00+00:00")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "queued", None, "queued")]


def test_missed_hourly_starts_are_caught_up_as_one_run(
    store: Store,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("0 * * * *")
    made_before(store, tenant, flow_id, "09:00", skipped=True)
    clock.at = at("12:20")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id)[1:] == [
        Shown("10:00", "skipped", "caught up as one run", None),
        Shown("11:00", "skipped", "caught up as one run", None),
        Shown("12:00", "queued", None, "queued"),
    ]


def test_missed_starts_caught_up_each_queue_behind_one_another_whatever_the_overlap(
    store: Store,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("0 * * * *", catch_up="each", overlap="skip")
    made_before(store, tenant, flow_id, "09:00", skipped=True)
    clock.at = at("12:20")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id)[1:] == [
        Shown("10:00", "queued", None, "queued"),
        Shown("11:00", "queued", None, "waiting"),
        Shown("12:00", "queued", None, "waiting"),
    ]


def test_missed_starts_older_than_the_catch_up_cap_are_skipped(
    store: Store,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("0 * * * *", catch_up="each")
    made_before(store, tenant, flow_id, "08:00", skipped=True)
    clock.at = at("12:20")

    tick(timed_store, scheduler, term, catch_up_cap=2)

    assert [(run.at, run.reason) for run in runs_of(database_url, flow_id)[1:]] == [
        ("09:00", "over the catch-up cap"),
        ("10:00", "over the catch-up cap"),
        ("11:00", None),
        ("12:00", None),
    ]


def test_a_start_while_the_last_run_is_going_is_skipped_when_the_flow_says_skip(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="skip")
    made_before(store, tenant, flow_id, "11:59")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id)[1:] == [Shown("12:00", "skipped", "previous run still going", None)]


def test_a_start_while_the_last_run_is_going_waits_behind_it_when_the_flow_says_queue(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="queue")
    made_before(store, tenant, flow_id, "11:59")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id)[1:] == [Shown("12:00", "queued", None, "waiting")]


def test_a_start_while_the_last_run_is_going_cancels_it_when_the_flow_says_cancel(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="cancel")
    made_before(store, tenant, flow_id, "11:59")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [
        Shown("11:59", "cancelled", None, "cancelled"),
        Shown("12:00", "queued", None, "queued"),
    ]


def hand_run(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key="by-hand"))
        assert run_id is not None
        add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
    return run_id


def state_of(database_url: str, run_id: UUID) -> str:
    with psycopg.connect(database_url) as connection:
        row = connection.execute("SELECT state FROM fcon.run WHERE id = %s", [run_id]).fetchone()
    assert row is not None
    return str(row[0])


def test_a_hand_started_run_is_never_cancelled_so_the_new_run_waits_behind_it(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="cancel")
    by_hand = hand_run(store, tenant, flow_id)

    tick(timed_store, scheduler, term)

    assert state_of(database_url, by_hand) == "queued"
    assert runs_of(database_url, flow_id) == [Shown("12:00", "queued", None, "waiting")]


def test_a_days_run_going_is_not_an_earlier_run_still_going(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="skip")
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id, "day", day=NOW.date(), time_zone="UTC"))

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "queued", None, "queued")]


def test_a_tick_in_a_term_that_has_passed_writes_nothing(
    database_url: str,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
):
    flow_id = scheduled_flow()
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("UPDATE fcon.scheduler_leader SET term = term + 1")

    with pytest.raises(LostLeadershipError):
        tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == []


def test_a_flow_whose_schedule_cannot_be_read_is_skipped_and_logged(
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
):
    unreadable = scheduled_flow(time_zone="Mars/Olympus")
    readable = scheduled_flow()

    with caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f"tenant {tenant.tenant_id}: flow {unreadable}: schedule cannot be read, skipped" in caplog.text
    assert runs_of(database_url, unreadable) == []
    assert len(runs_of(database_url, readable)) == 1


def test_a_flow_paused_until_a_time_that_cannot_be_read_is_skipped(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow(paused_until="soon")

    tick(timed_store, scheduler, term)

    assert runs_of(database_url, flow_id) == []


def test_a_start_made_is_logged_with_its_tenant_flow_time_and_state(
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    caplog: pytest.LogCaptureFixture,
):
    flow_id = scheduled_flow()

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f"tenant {tenant.tenant_id}: flow {flow_id}: start at 2026-12-08T12:00:00+00:00 queued" in caplog.text


def test_a_start_skipped_is_logged_with_its_reason(
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    caplog: pytest.LogCaptureFixture,
):
    flow_id = scheduled_flow(on="off")

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert (
        f"tenant {tenant.tenant_id}: flow {flow_id}: start at 2026-12-08T12:00:00+00:00 skipped: flow switched off"
        in caplog.text
    )


def test_a_new_run_waiting_behind_another_is_logged_so(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    caplog: pytest.LogCaptureFixture,
):
    flow_id = scheduled_flow(overlap="queue")
    made_before(store, tenant, flow_id, "11:59")

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f"flow {flow_id}: start at 2026-12-08T12:00:00+00:00 queued behind the run before it" in caplog.text


class QuickToGiveUp:
    """Connections that wait at most a tenth of a second for a lock, as the product's wait at most five."""

    def __init__(self, url: str) -> None:
        self.url = url

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        with psycopg.connect(self.url, options="-c lock_timeout=100ms") as connection:
            yield connection


def test_a_store_error_on_one_flow_is_logged_and_the_others_go_on(
    store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
):
    locked = scheduled_flow(overlap="cancel")
    earlier = made_before(store, tenant, locked, "11:59")
    other = scheduled_flow()
    quick = Store(QuickToGiveUp(database_url), clock, new_id)

    with psycopg.connect(database_url) as holder, caplog.at_level(logging.WARNING, logger="fcon.scheduler"):
        holder.execute("SELECT id FROM fcon.run WHERE id = %s FOR UPDATE", [earlier])
        tick(quick, scheduler, term)

    assert f"tenant {tenant.tenant_id}: flow {locked}: not scheduled, tried again next tick" in caplog.text
    assert len(runs_of(database_url, other)) == 1


def wait_until_the_tick_waits_to_add_its_run(database_url: str) -> None:
    """Returns once another connection waits for a lock while adding a run; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as connection:
        while time.monotonic() < deadline:
            row = connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                """ AND wait_event_type = 'Lock' AND query LIKE 'INSERT INTO "fcon"."run"%'"""
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail("the tick never waited to add its run")


def test_a_start_the_leader_before_made_meanwhile_is_left_alone(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    """The leader before this one wrote the start just as this one, having read none, adds it: its run stays as it was."""
    flow_id = scheduled_flow()
    ticking = threading.Thread(target=tick, args=(timed_store, scheduler, term))

    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id, "schedule", scheduled_at=at("12:00"), skip_reason="paused"))
        ticking.start()
        wait_until_the_tick_waits_to_add_its_run(database_url)
    ticking.join(timeout=10)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "skipped", "paused", None)]


def test_any_error_on_one_flow_is_logged_and_the_others_go_on(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
    caplog: pytest.LogCaptureFixture,
):
    """A definition recorded with a schedule that is not text (a bug's): the error is no store's, and no schedule's."""
    broken = scheduled_flow("none")
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.operator_setting SET value = NULL"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s AND setting = 'schedule'",
            {"id": broken},
        )
        version = tx.fetch_one(
            VersionId,
            "SELECT package_version_id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": broken},
        )
        assert version is not None
        tx.insert(
            CATALOG_DEFINITION,
            {
                "package_version_id": version.package_version_id,
                "entry_id": broken,
                "name": "flows.daily",
                "definition": Jsonb({"settings": {"schedule": 5}}),
            },
        )
    other = scheduled_flow()

    with caplog.at_level(logging.ERROR, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f"tenant {tenant.tenant_id}: flow {broken}: not scheduled, tried again next tick" in caplog.text
    assert len(runs_of(database_url, other)) == 1


def test_a_tick_makes_at_most_its_share_of_starts_of_a_flow_carrying_on_at_the_next(
    store: Store,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("0 * * * *")
    made_before(store, tenant, flow_id, "06:00", skipped=True)
    clock.at = at("12:20")

    tick(timed_store, scheduler, term, starts_per_tick=2)
    after_one = len(runs_of(database_url, flow_id))
    for _ in range(3):
        tick(timed_store, scheduler, term, starts_per_tick=2)

    assert after_one == 3
    assert runs_of(database_url, flow_id)[1:] == [
        *(Shown(f"{hour:02}:00", "skipped", "caught up as one run", None) for hour in range(7, 12)),
        Shown("12:00", "queued", None, "queued"),
    ]


def test_the_catch_up_cap_counts_every_missed_start_across_ticks(
    store: Store,
    timed_store: Store,
    clock: FixedClock,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("0 * * * *", catch_up="each")
    made_before(store, tenant, flow_id, "08:00", skipped=True)
    clock.at = at("12:20")

    for _ in range(4):
        tick(timed_store, scheduler, term, catch_up_cap=2, starts_per_tick=1)

    assert [(run.at, run.reason) for run in runs_of(database_url, flow_id)[1:]] == [
        ("09:00", "over the catch-up cap"),
        ("10:00", "over the catch-up cap"),
        ("11:00", None),
        ("12:00", None),
    ]


def test_a_tick_asked_to_stop_starts_no_more_flows(
    timed_store: Store, scheduler: Context, term: int, scheduled_flow: ScheduledFlow, database_url: str
):
    flow_id = scheduled_flow()

    tick(timed_store, scheduler, term, should_stop=lambda: True)

    assert runs_of(database_url, flow_id) == []


def wait_until_the_tick_waits_for_a_run(database_url: str) -> None:
    """Returns once another connection waits for a lock on a run; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as connection:
        while time.monotonic() < deadline:
            row = connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND wait_event_type = 'Lock' AND query LIKE '%FROM fcon.run%FOR UPDATE%'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail("the tick never waited for a run")


def test_a_run_a_worker_starts_while_the_tick_decides_is_still_cancelled(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    """The worker's start moves the earlier run's row version just as the tick reads it to cancel it."""
    flow_id = scheduled_flow(overlap="cancel")
    earlier = made_before(store, tenant, flow_id, "11:59")
    ticking = threading.Thread(target=tick, args=(timed_store, scheduler, term))

    with store.transaction(tenant) as tx:
        start_run(tx, earlier)
        ticking.start()
        wait_until_the_tick_waits_for_a_run(database_url)
    ticking.join(timeout=10)

    assert [(run.at, run.state) for run in runs_of(database_url, flow_id)] == [
        ("11:59", "cancelled"),
        ("12:00", "queued"),
    ]


def wait_until_done_or_waiting(ticking: threading.Thread, database_url: str) -> None:
    """Returns once the tick has ended, or waits for a lock; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as connection:
        while time.monotonic() < deadline and ticking.is_alive():
            row = connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    if ticking.is_alive():
        pytest.fail("the tick neither ended nor waited for a lock")


def test_a_start_decided_while_a_run_by_hand_starts_sees_it_so_two_runs_never_go_at_once(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    """Run now holds the flow while it adds its run; the tick waits for it, then sees the run (#209 candidate 7)."""
    flow_id = scheduled_flow(overlap="skip")
    ticking = threading.Thread(target=tick, args=(timed_store, scheduler, term))

    with store.transaction(tenant) as tx:
        started = begin_run(tx, NewRun(flow_id, "hand", start_key="by-hand"))
        assert started is not None
        add_task(tx, NewTask("plan", flow_id, "1.0", run_id=started.id))
        ticking.start()
        wait_until_done_or_waiting(ticking, database_url)
    ticking.join(timeout=10)

    assert runs_of(database_url, flow_id) == [Shown("12:00", "skipped", "previous run still going", None)]


def test_a_flow_that_waits_for_its_data_is_no_entry_whatever_its_schedule(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    """Its runs start when its period is ready, never on a schedule, an operator's or a row's (review D19)."""
    flow_id = scheduled_flow("0 6 * * *")
    with_rows(store, tenant, flow_id, ("store-01", "5 * * * *"), ready={"datasets": [], "period": "day"})

    assert entries_of(timed_store, scheduler, tenant) == []


# -- a flow over a table of slices (issue 94, design decision 5) -----------------------------------------


def with_rows(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    *rows: tuple[str, str | None],
    flow_schedule: str | None = None,
    ready: dict[str, object] | None = None,
) -> None:
    """Gives the flow's definition a row per (store, schedule), the code's flow schedule and its `ready` when given."""
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            VersionId,
            "SELECT package_version_id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow_id},
        )
        assert version is not None
        slices = [{"values": {"store": name}, "schedule": schedule} for name, schedule in rows]
        tx.insert(
            CATALOG_DEFINITION,
            {
                "package_version_id": version.package_version_id,
                "entry_id": flow_id,
                "name": "flows.sales",
                "definition": Jsonb(
                    {"settings": {} if flow_schedule is None else {"schedule": flow_schedule}, "slices": slices}
                    | ({} if ready is None else {"ready": ready})
                ),
            },
        )


@dataclass(frozen=True)
class SliceRun:
    at: str
    store: str | None
    state: str


def slice_runs_of(database_url: str, flow_id: UUID) -> list[SliceRun]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT scheduled_at, slice ->> 'store', state FROM fcon.run"
            " WHERE flow_id = %s AND started_by = 'schedule' ORDER BY scheduled_at, slice ->> 'store'",
            [flow_id],
        ).fetchall()
    return [SliceRun(f"{when:%H:%M}", store, state) for when, store, state in rows]


def test_a_flow_over_a_table_is_an_entry_per_row_on_its_rows_schedule_or_the_codes(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("none")
    with store.transaction(tenant) as tx:  # no operator's schedule: the code's, for the flow and each row
        tx.execute(
            "UPDATE fcon.operator_setting SET value = NULL"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s AND setting = 'schedule'",
            {"id": flow_id},
        )
    with_rows(store, tenant, flow_id, ("store-01", "5 * * * *"), ("store-02", None), flow_schedule="0 6 * * *")

    entries = entries_of(timed_store, scheduler, tenant)

    assert [(entry.slice, entry.setting("schedule")) for entry in entries] == [
        ({"store": "store-01"}, "5 * * * *"),
        ({"store": "store-02"}, "0 6 * * *"),
    ]


def test_two_rows_due_at_one_minute_each_get_a_run_of_their_slice(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow()
    with_rows(store, tenant, flow_id, ("store-01", None), ("store-02", None))

    tick(timed_store, scheduler, term)

    assert slice_runs_of(database_url, flow_id) == [
        SliceRun("12:00", "store-01", "queued"),
        SliceRun("12:00", "store-02", "queued"),
    ]


def test_a_rows_timetable_resumes_after_its_own_latest_run(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow()
    with_rows(store, tenant, flow_id, ("store-01", None), ("store-02", None))
    with store.transaction(tenant) as tx:
        add_run(
            tx, NewRun(flow_id, "schedule", scheduled_at=at("11:58"), skip_reason="paused", slice={"store": "store-01"})
        )

    tick(timed_store, scheduler, term)

    assert [run.at for run in slice_runs_of(database_url, flow_id) if run.store == "store-01"] == [
        "11:58",
        "11:59",
        "12:00",
    ]


def test_a_rows_start_skips_only_for_its_own_slices_run_still_going(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow(overlap="skip")
    with_rows(store, tenant, flow_id, ("store-01", None), ("store-02", None))
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id, "schedule", scheduled_at=at("11:59"), slice={"store": "store-01"}))
        add_run(
            tx, NewRun(flow_id, "schedule", scheduled_at=at("11:59"), slice={"store": "store-02"}, skip_reason="paused")
        )

    tick(timed_store, scheduler, term)

    assert slice_runs_of(database_url, flow_id)[2:] == [
        SliceRun("12:00", "store-01", "skipped"),
        SliceRun("12:00", "store-02", "queued"),
    ]


def test_a_rows_start_is_logged_naming_its_slice(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    caplog: pytest.LogCaptureFixture,
):
    flow_id = scheduled_flow()
    with_rows(store, tenant, flow_id, ("store-01", None))

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f'flow {flow_id}: slice {{"store": "store-01"}}: start at 2026-12-08T12:00:00+00:00 queued' in caplog.text


def test_an_operators_schedule_for_the_flow_overrides_each_rows_own(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("0 6 * * *")  # the operator's value
    with_rows(store, tenant, flow_id, ("store-01", "5 * * * *"))

    (entry,) = entries_of(timed_store, scheduler, tenant)

    assert entry.setting("schedule") == "0 6 * * *"


# -- a dataset's full comparison (several-triggers, design decision 2) ----------------------------


def with_comparison(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    code: str | None = "0 2 * * *",
    *,
    operator: str | None = None,
    compares: bool = True,
) -> None:
    """Gives the flow a dataset in its package version, declaring a comparison on `code`'s schedule when it `compares`.

    `operator`, when given, is the operator's value of the dataset's comparison schedule.
    """
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            VersionId,
            "SELECT package_version_id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow_id},
        )
        assert version is not None
        name = f"orders-{flow_id.hex[:8]}"
        dataset = tx.insert(
            CATALOG_ENTRY,
            {
                "kind": "dataset",
                "name": name,
                "package": "flows",
                "package_version_id": version.package_version_id,
                "is_in_code": True,
            },
        )
        settings = {} if code is None else {"full-comparison-schedule": code}
        compare = {"compare": {"schedule": code or "0 2 * * *"}} if compares else {}
        for entry_id, entry_name, definition in (
            (flow_id, "flows.daily", {"dataset": name}),
            (dataset["id"], name, {"change": {"kind": "cursor"}, "settings": settings} | compare),
        ):
            tx.insert(
                CATALOG_DEFINITION,
                {
                    "package_version_id": version.package_version_id,
                    "entry_id": entry_id,
                    "name": entry_name,
                    "definition": Jsonb(definition),
                },
            )
        if operator is not None:
            tx.insert(
                OPERATOR_SETTING,
                {"entry_id": dataset["id"], "setting": "full-comparison-schedule", "value": operator},
            )


def comparisons_of(entries: list[ScheduleEntry]) -> list[tuple[bool, str]]:
    return [(entry.is_comparison, entry.setting("schedule")) for entry in entries]


def test_a_dataset_that_declares_a_comparison_gives_its_flow_a_comparison_entry_on_the_codes_schedule(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("every 15m", overlap="queue")
    with_comparison(store, tenant, flow_id)

    entries = entries_of(timed_store, scheduler, tenant)

    assert comparisons_of(entries) == [(False, "every 15m"), (True, "0 2 * * *")]
    assert entries[1].setting("overlap") == "queue"


def test_the_operators_comparison_schedule_is_the_one_in_force(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("every 15m")
    with_comparison(store, tenant, flow_id, operator="0 3 * * *")

    assert comparisons_of(entries_of(timed_store, scheduler, tenant)) == [(False, "every 15m"), (True, "0 3 * * *")]


def test_a_comparison_switched_off_by_the_operator_is_no_entry(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("every 15m")
    with_comparison(store, tenant, flow_id, operator="none")

    assert comparisons_of(entries_of(timed_store, scheduler, tenant)) == [(False, "every 15m")]


def test_a_comparison_entry_exists_when_the_flows_own_schedule_is_none(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("none")
    with_comparison(store, tenant, flow_id)

    assert comparisons_of(entries_of(timed_store, scheduler, tenant)) == [(True, "0 2 * * *")]


def test_a_dataset_that_declares_no_comparison_gives_none_whatever_its_setting(
    store: Store, timed_store: Store, scheduler: Context, tenant: Context, scheduled_flow: ScheduledFlow
):
    flow_id = scheduled_flow("every 15m")
    with_comparison(store, tenant, flow_id, operator="0 3 * * *", compares=False)

    assert comparisons_of(entries_of(timed_store, scheduler, tenant)) == [(False, "every 15m")]


@dataclass(frozen=True)
class KindOfRun:
    at: str
    is_comparison: bool
    state: str


def kinds_of_runs(database_url: str, flow_id: UUID) -> list[KindOfRun]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT scheduled_at, is_comparison, state FROM fcon.run"
            " WHERE flow_id = %s AND started_by = 'schedule' ORDER BY scheduled_at, is_comparison",
            [flow_id],
        ).fetchall()
    return [KindOfRun(f"{when:%H:%M}", is_comparison, state) for when, is_comparison, state in rows]


def test_a_comparison_and_a_poll_due_at_one_minute_each_get_a_run(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow()
    with_comparison(store, tenant, flow_id, "* * * * *")

    tick(timed_store, scheduler, term)

    assert kinds_of_runs(database_url, flow_id) == [
        KindOfRun("12:00", False, "queued"),
        KindOfRun("12:00", True, "queued"),
    ]


def test_a_comparisons_plan_task_carries_the_comparison_trigger(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    """So it is claimed and counted as the comparison's, not the poll's (ADR 0056)."""
    flow_id = scheduled_flow()
    with_comparison(store, tenant, flow_id, "* * * * *")

    tick(timed_store, scheduler, term)

    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT run.is_comparison, task.trigger FROM fcon.task JOIN fcon.run ON run.id = task.run_id"
            " WHERE task.flow_id = %s AND task.kind = 'plan' ORDER BY run.is_comparison",
            [flow_id],
        ).fetchall()
    assert rows == [(False, "poll"), (True, "comparison")]


def test_a_poll_still_going_never_makes_a_comparison_skip(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("none", overlap="skip")
    with_comparison(store, tenant, flow_id, "* * * * *")
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id, "schedule", scheduled_at=at("11:59")))  # a poll's, still queued

    tick(timed_store, scheduler, term)

    assert kinds_of_runs(database_url, flow_id) == [
        KindOfRun("11:59", False, "queued"),
        KindOfRun("12:00", True, "queued"),
    ]


def test_a_comparisons_timetable_resumes_after_its_own_latest_run(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    database_url: str,
):
    flow_id = scheduled_flow("none")
    with_comparison(store, tenant, flow_id, "* * * * *")
    with store.transaction(tenant) as tx:
        add_run(tx, NewRun(flow_id, "schedule", scheduled_at=at("11:58"), skip_reason="paused", is_comparison=True))
        add_run(tx, NewRun(flow_id, "schedule", scheduled_at=at("12:00"), skip_reason="paused"))  # a poll's

    tick(timed_store, scheduler, term)

    assert [run.at for run in kinds_of_runs(database_url, flow_id) if run.is_comparison] == ["11:58", "11:59", "12:00"]


def test_a_comparisons_start_is_logged_so(
    store: Store,
    timed_store: Store,
    scheduler: Context,
    tenant: Context,
    term: int,
    scheduled_flow: ScheduledFlow,
    caplog: pytest.LogCaptureFixture,
):
    flow_id = scheduled_flow("none")
    with_comparison(store, tenant, flow_id, "* * * * *")

    with caplog.at_level(logging.INFO, logger="fcon.scheduler"):
        tick(timed_store, scheduler, term)

    assert f"flow {flow_id}: comparison: start at 2026-12-08T12:00:00+00:00 queued" in caplog.text
