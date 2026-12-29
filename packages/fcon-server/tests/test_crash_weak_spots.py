"""The weak spots found by reading the code for the crash tests, each shown by a test (fault-tests, design § Weak spots).

Each test says what must hold and is marked with the fault it shows (`crash_kit.known_fault`): it fails
today, and turns the run red once the fault is fixed, until its mark is removed.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta

import psycopg
import pytest
from crash_kit import SETTINGS, CrashHub, Opens, known_fault, must
from outside_systems import NotSeenError, backwards, doubled
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from relay import Relay

from fcon_server.engine.leader import Leadership
from fcon_server.store.clock import SystemClock
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.worker.renewal import Renewal

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


def killed_after_a(kind: str, hub: CrashHub) -> Callable[[], bool]:
    """When a worker dies: once the outside systems got one more request of this kind, before it writes anything more."""
    before = len(hub.outside.requests())
    return lambda: any(each.kind == kind for each in hub.outside.requests()[before:])


@known_fault("#202", "a delivery whose worker died three times stays marked as being sent, and holds its slice")
def test_a_delivery_that_kills_its_worker_three_times_ends_failed(opens: Opens):
    with opens("orders-copy") as hub:
        hub.outside.change({"id": 1})
        hub.push(1)
        hub.run_next(hub.worker(), "seal")

        for _ in range(3):
            worker = hub.worker(killed_after_a("write", hub))
            hub.run_next(worker, "deliver")
            assert worker.is_dead
            hub.take_over()

        assert hub.states("task")[-1] == "failed"
        must(hub.states("delivery") == ["failed"], f"the delivery is {hub.states('delivery')}, though nothing sends it")


@known_fault("#220", "a post not visible yet when its worker dies is posted again")
def test_a_post_that_a_search_does_not_show_yet_is_not_posted_twice(opens: Opens):
    with opens("orders-searched") as hub:
        hub.outside.recognises("searched", "search", shows_late=True)
        hub.outside.change({"id": 1})
        hub.push(1)
        worker = hub.worker(killed_after_a("write", hub))
        hub.run_until_quiet(worker)
        assert worker.is_dead

        hub.finish()

        assert hub.outside.requests("find")  # it searched first, as it must
        must(not doubled(hub.outside.effects()), "the warehouse has the order twice")


@known_fault("#255", "a worker frozen as it sends goes on when it wakes, its delivery long finished by another")
def test_a_worker_that_wakes_up_sends_nothing_older_than_what_was_sent_since(opens: Opens):
    with opens("orders-copy") as hub:
        hub.outside.change({"id": 1})
        hub.push(1)
        hub.run_next(hub.worker(), "seal")
        frozen, wakes = threading.Event(), threading.Event()

        def freeze_once_sending(_write: int) -> None:
            if not frozen.is_set() and is_sending(hub):
                frozen.set()
                wakes.wait(60)

        worker = hub.worker()
        worker.connections.after_each = freeze_once_sending
        claimed = hub.claimed(["deliver"])
        assert claimed is not None
        running = worker.in_background(claimed)
        assert frozen.wait(20)
        hub.outside.change({"id": 1})
        hub.push(1)
        hub.finish()  # another worker sends the first change, then the second

        wakes.set()
        running.join(30)

        assert not running.is_alive()
        must(not backwards(hub.outside.effects()), "the older change landed on the newer one")


def is_sending(hub: CrashHub) -> bool:
    """Whether a delivery's block was marked as being sent."""
    with psycopg.connect(hub.database_url) as connection:
        found = connection.execute(
            "SELECT 1 FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND block_started IS NOT NULL",
            {"tenant_id": hub.tenant.tenant_id},
        ).fetchone()
    return found is not None


@known_fault("#255", "a worker's process killed alone leaves its package's process sending the rest of its block")
def test_a_worker_killed_alone_leaves_nothing_sending(opens: Opens):
    orders = (1, 2, 3)
    with opens("orders-each") as hub:
        hub.outside.change(*({"id": each} for each in orders))
        hub.push(*orders)
        hub.outside.hold("write", most=1)  # the first of the three requests; the others follow its answer
        worker = hub.real_worker()
        hub.outside.wait_held("write")
        worker.kill_alone()
        hub.outside.change(*({"id": each} for each in orders))
        hub.push(*orders)
        hub.finish()
        sent = len(hub.outside.requests("write"))

        hub.outside.let_go("write")
        with suppress(NotSeenError):  # none came: as it must be
            hub.outside.wait_for(lambda: len(hub.outside.requests("write")) > sent, "one more", timeout_s=10)

        later = [each.keys for each in hub.outside.requests("write")[sent:]]
        must(not later, f"the dead worker's package went on to send {later}")


@pytest.fixture
def silent(database_url: str) -> Iterator[tuple[Relay, Store]]:
    """A way to the database that a test can silence, and a store whose connections take it, as a worker's do."""
    given = conninfo_to_dict(database_url)  # the relay listens on 127.0.0.1 and passes on to the database's own address
    with Relay((str(given["host"]), int(str(given["port"])))).running() as relay:
        source = OneConnectionEach(make_conninfo(database_url, host="127.0.0.1", port=relay.port), "fcon-crash-test")
        yield relay, Store(source, SystemClock(), new_id)


@known_fault("#256", "a renewal on a silent connection never returns, so the task is not given up")
def test_a_worker_that_the_database_stops_answering_gives_its_task_up_before_its_lease_ends(
    opens: Opens, silent: tuple[Relay, Store]
):
    relay, store = silent
    with opens("orders-copy") as hub:
        hub.outside.change({"id": 1})
        hub.push(1)
        claimed = hub.claimed(["seal"])
        assert claimed is not None
        settings = replace(SETTINGS, lease=timedelta(seconds=3), renew_every=timedelta(seconds=1))
        renewal = Renewal(store, hub.tenant, claimed, settings, lambda: None)
        renewal.start()
        time.sleep(1.5)

        relay.silence()
        given_up = renewal.given_up.wait(settings.lease.total_seconds())

        relay.cut()
        renewal.finish()
        must(given_up, "it still holds the task, though its lease ended")


LEADS = """
import sys, time
from fcon_server.engine.leader import Leadership
from fcon_server.store.clock import SystemClock
leadership = Leadership(sys.argv[1], "frozen:1", SystemClock())
print(leadership.hold(), flush=True)
time.sleep(600)
"""
NOTICED_WITHIN_S = 30.0  # a server whose machine is gone is noticed in 25 seconds (`leader._LIVENESS`)


def leading_process(arguments: Sequence[str]) -> subprocess.Popen[bytes]:
    """A server process that leads the scheduling, once it said so."""
    process = subprocess.Popen([sys.executable, "-c", LEADS, *arguments], stdout=subprocess.PIPE)
    assert process.stdout is not None
    assert process.stdout.readline().strip() == b"1"
    return process


@known_fault("#257", "a frozen server's database session lives on, so its lock stays and no other server schedules")
def test_another_server_schedules_once_the_one_that_did_is_frozen(empty_database_url: str):
    upgrade(empty_database_url, SystemClock())
    with leading_process([empty_database_url]) as frozen:
        other = Leadership(empty_database_url, "running:2", SystemClock())
        try:
            os.kill(frozen.pid, signal.SIGSTOP)
            deadline = time.monotonic() + NOTICED_WITHIN_S
            while (term := other.hold()) is None and time.monotonic() < deadline:
                time.sleep(1)
        finally:
            other.step_down()
            frozen.kill()
    must(term == 2, f"no server scheduled for {NOTICED_WITHIN_S:.0f} seconds")


@known_fault("#258", "an event whose seal kills its worker each time is tried for ever, and never set aside")
def test_an_event_that_kills_its_worker_every_time_is_set_aside(opens: Opens):
    with opens("orders-copy") as hub:
        hub.outside.change({"id": 1})
        hub.push(1)

        for _ in range(9):  # three times over what fails any other task
            claimed = hub.claimed(["seal"])
            if claimed is None:
                break
            hub.worker(killed_after_a("fetch", hub)).run(claimed)
            hub.take_over()

        must(hub.states("event") != ["waiting"], f"it still waits, its seals {hub.states('task')}")


@known_fault("#254", "nothing wakes a delivery when the one ahead of it is done: each look costs its queue a minute")
def test_a_delivery_goes_as_soon_as_the_one_ahead_of_it_is_done(opens: Opens):
    with opens("orders-copy") as hub:
        for each in (1, 2):
            hub.outside.change({"id": each})
            hub.push(each)
            hub.run_next(hub.worker(), "seal")
        hub.outside.hold("write", most=1)
        first = hub.claimed(["deliver"])
        assert first is not None
        sending = hub.worker().in_background(first)
        hub.outside.wait_held("write")
        hub.run_next(hub.worker(), "deliver")  # it looks, and waits behind the first
        assert hub.states("delivery") == ["applying", "waiting"]

        hub.outside.let_go("write")
        sending.join(30)

        assert hub.states("delivery") == ["applied", "waiting"]
        must(not hub.ids(STILL_WAITS), "its turn has come, and it waits out its minute all the same")


STILL_WAITS = """
    SELECT id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'deliver' AND state = 'queued' AND not_before > statement_timestamp()
"""
