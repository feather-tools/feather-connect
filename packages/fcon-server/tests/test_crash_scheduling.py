"""The server that schedules killed, frozen or with a wrong clock: every start still gets one run (fault-tests, T5).

Two servers' scheduler loops run on the test's database, stepped by hand. The one that dies loses its database
session, as a killed process does; one that only freezes keeps it (`test_crash_weak_spots`, E).
"""

import threading
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from crash_kit import CrashHub, Fault, Kill, Opens, WorkerKilled
from database_kit import free_the_scheduler

from fcon_server.engine.leader import Leadership
from fcon_server.engine.scheduler_loop import SchedulerLoop
from fcon_server.store.clock import Clock, FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

MINUTE = timedelta(minutes=1)
LOOP = Context(tenant_id="default", actor="system:scheduler", request_id="crash-loop")


class Server:
    """One server's scheduler: its own connections, its own clock, and its try at leading."""

    def __init__(self, hub: CrashHub, name: str, clock: Clock, kill: Fault | None = None) -> None:
        self.connections = hub.killable(kill)
        self._leadership = Leadership(hub.database_url, name, clock)
        self._loop = SchedulerLoop(Store(self.connections, clock, new_id), self._leadership, LOOP)

    def step(self) -> bool:
        """What it does every 5 seconds; whether it was killed at it, its session with the database then gone."""
        self.connections.count_the_writes_of(threading.current_thread())
        try:
            self._loop.step()
        except WorkerKilled:
            self.end()
            return True
        return False

    def end(self) -> None:
        """Steps down, which ends its lease, if its session with the database still lets it."""
        self._leadership.step_down()


@pytest.fixture(autouse=True)
def alone_in_the_code(database_url: str) -> None:
    """Every earlier test's flows leave the code, so a scheduler's step works through the test's own alone.

    It works through every tenant's flows: another test's would add to its writes, each one a kill these tests make,
    and take the turns of the test's own (a flow that waits for its data missed hours after the other crash tests).
    """
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE is_in_code")


@pytest.fixture
def scheduled(opens: Opens, database_url: str) -> Iterator[CrashHub]:
    """A hub whose poll starts every minute; its flows leave the code at the end, for no later test's tick to see them."""
    with opens("polled-copy") as hub:
        hub.set("polled-copy", schedule="* * * * *")
        with out_of_the_code_after(hub, database_url):
            yield hub


@contextmanager
def out_of_the_code_after(hub: CrashHub, database_url: str) -> Generator[None]:
    """The tenant's flows leave the code once the block ends."""
    yield
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s",
            {"tenant_id": hub.tenant.tenant_id},
        )


def was_read_at(hub: CrashHub, at: datetime) -> None:
    """The tenant's last reads were made at this time, which only the database's clock can say."""
    with psycopg.connect(hub.database_url) as connection:
        connection.execute(
            "UPDATE fcon.partition SET last_read_at = %(at)s WHERE tenant_id = %(tenant_id)s",
            {"at": at, "tenant_id": hub.tenant.tenant_id},
        )


def start_keys(hub: CrashHub) -> list[str]:
    """What the tenant's runs that readiness started were started for, in order."""
    with psycopg.connect(hub.database_url) as connection:
        rows = connection.execute(
            "SELECT start_key FROM fcon.run WHERE tenant_id = %(tenant_id)s AND started_by = 'readiness' ORDER BY 1",
            {"tenant_id": hub.tenant.tenant_id},
        ).fetchall()
    return [str(key) for (key,) in rows]


def starts(hub: CrashHub) -> list[datetime]:
    """The starts of the tenant's scheduled runs, in order."""
    with psycopg.connect(hub.database_url) as connection:
        rows = connection.execute(
            "SELECT scheduled_at FROM fcon.run WHERE tenant_id = %(tenant_id)s AND started_by = 'schedule' ORDER BY 1",
            {"tenant_id": hub.tenant.tenant_id},
        ).fetchall()
    return [when.astimezone(UTC) for (when,) in rows]


def killed_then_stepped_by_another(hub: CrashHub, clock: Clock, write: int) -> bool:
    """One server's step, killed after this many writes, then another's; whether the first was killed."""
    dying = Server(hub, f"dying:{write}", clock, Kill(write, is_before_next=write == 0))
    killed = dying.step()
    dying.end()
    drop_the_leaders_session(hub.database_url)  # and is seen gone: the other tries for the lead only once
    other = Server(hub, f"other:{write}", clock)
    other.step()
    other.end()
    return killed


def this_minute() -> datetime:
    return datetime.now(UTC).replace(second=30, microsecond=0)


def test_a_server_killed_around_each_write_of_its_step_leaves_one_run_for_each_start(scheduled: CrashHub):
    clock = FixedClock(this_minute())
    steps, killed = 0, True
    while killed:
        killed = killed_then_stepped_by_another(scheduled, clock, steps)
        scheduled.outside.change({"id": 1})
        scheduled.run_until_quiet(scheduled.worker())
        steps += 1
        clock.at += MINUTE

    first = starts(scheduled)[0]
    assert starts(scheduled) == [first + each * MINUTE for each in range(steps)]
    assert steps > 3  # the scan, the start, the readiness check, the budgets and the sweeper's jobs, at least
    scheduled.settled("polled-out")


def test_a_server_killed_around_each_write_starts_a_ready_flow_once_for_each_period(opens: Opens, database_url: str):
    with opens("closing-copy", "report") as hub, out_of_the_code_after(hub, database_url):
        clock = FixedClock(datetime.now(UTC))
        steps, killed = 0, True
        while killed:
            hub.outside.change({"id": 1})
            hub.start("closing-copy")  # a read in each hour, through the whole of it: so its period is ready
            hub.run_until_quiet(hub.worker())
            was_read_at(hub, clock.at)
            killed = killed_then_stepped_by_another(hub, clock, steps)
            hub.run_until_quiet(hub.worker())
            steps += 1
            clock.at += timedelta(hours=1)

        ready = start_keys(hub)
        assert len(ready) == len(set(ready)) >= steps  # each hour once
        hub.settled("closing-out", "report-out")


def test_a_server_frozen_in_its_step_starts_nothing_once_another_took_over(scheduled: CrashHub):
    clock = FixedClock(this_minute())
    frozen, wakes = threading.Event(), threading.Event()

    def freeze_after_its_scan(_write: int) -> None:
        if not frozen.is_set():
            frozen.set()
            wakes.wait(60)

    first, second = Server(scheduled, "frozen:1", clock), Server(scheduled, "running:2", clock)
    first.connections.after_each = freeze_after_its_scan
    stepping = threading.Thread(target=first.step, daemon=True)
    stepping.start()
    assert frozen.wait(20)
    drop_the_leaders_session(scheduled.database_url)  # its machine is gone, as far as the database can tell
    second.step()
    made = starts(scheduled)

    wakes.set()
    stepping.join(30)
    first.step()

    assert len(made) == 1
    assert starts(scheduled) == made
    for each in (first, second):
        each.end()


def drop_the_leaders_session(database_url: str) -> None:
    """The leader's session is given up and its lease runs out, as when its machine stops answering."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity"
            " WHERE application_name = 'fcon-scheduler' AND datname = current_database()"
        )
    free_the_scheduler(database_url)


@pytest.mark.parametrize("minutes_ahead", [3, -3], ids=["the first is ahead", "the first is behind"])
def test_servers_whose_clocks_differ_leave_one_run_for_each_start(scheduled: CrashHub, minutes_ahead: int):
    now = this_minute()
    skewed, right = FixedClock(now + minutes_ahead * MINUTE), FixedClock(now)
    first, second = Server(scheduled, "skewed:1", skewed), Server(scheduled, "right:2", right)
    for _ in range(2):
        first.step()
        scheduled.run_until_quiet(scheduled.worker())
        skewed.at += MINUTE
        right.at += MINUTE
    first.end()

    for _ in range(4):
        second.step()
        scheduled.run_until_quiet(scheduled.worker())
        right.at += MINUTE
    second.end()

    made = starts(scheduled)
    assert made == [made[0] + each * MINUTE for each in range(len(made))]  # each minute once, none left out
