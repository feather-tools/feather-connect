"""Real worker processes killed, frozen or cut off from the database while they hold each kind of task (fault-tests, T2, T3, T6).

The other crash tests cut a worker's connections inside the test; here the operating system ends or stops a process
of its own (`crash_kit.RealWorker`), its package's process with it. The moment is certain all the same: the shop or
the warehouse holds a request, or the test holds a database lock the task needs, until the process is gone.
"""

import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager

import psycopg
import pytest
from crash_kit import CrashHub, Opens, RealWorker, blocked_by
from outside_systems import Kind, Moment
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from relay import Relay

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

SETTLES_S = 1.5  # how long a test watches for a write that must not come


def an_event(hub: CrashHub) -> None:
    hub.outside.change({"id": 1}, {"id": 2})
    hub.push(1, 2)


def a_poll(hub: CrashHub) -> None:
    hub.outside.change({"id": 1}, {"id": 2})
    hub.start("polled-copy")


type Begins = Callable[[CrashHub], None]
HELD: list[tuple[str, str, Begins, Kind, Moment]] = [
    ("orders-copy", "warehouse", an_event, "fetch", "before"),
    ("polled-copy", "polled-out", a_poll, "changes", "before"),
    ("polled-copy", "polled-out", a_poll, "write", "before"),
    ("polled-copy", "polled-out", a_poll, "write", "after"),
]
HELD_IDS = ["fetching", "reading", "sending", "waiting for the answer"]


@pytest.mark.parametrize(("flow", "route", "begin", "kind", "moment"), HELD, ids=HELD_IDS)
def test_a_worker_killed_with_a_request_out(  # what the worker does, and the moment it dies
    opens: Opens, flow: str, route: str, begin: Begins, kind: Kind, moment: Moment
):
    with opens(flow) as hub:
        begin(hub)
        hub.outside.hold(kind, moment)
        worker = hub.real_worker()
        hub.outside.wait_held(kind)

        worker.kill()
        hub.outside.drop(kind)
        hub.finish()

        hub.settled(route)


@contextmanager
def stuck_on_its_run(hub: CrashHub) -> Generator[psycopg.Connection[tuple[object, ...]]]:
    """A lock on the tenant's runs, which a plan's end and a seal need first: the next one waits in the middle of its write."""
    with psycopg.connect(hub.database_url) as holding:
        holding.execute(
            "SELECT id FROM fcon.run WHERE tenant_id = %(tenant_id)s FOR UPDATE", {"tenant_id": hub.tenant.tenant_id}
        )
        yield holding


@pytest.mark.parametrize("done_before", [(), ("plan", "read")], ids=["planning", "sealing"])
def test_a_worker_killed_in_the_middle_of_a_write(opens: Opens, done_before: tuple[str, ...]):
    with opens("polled-copy") as hub:
        a_poll(hub)
        first = hub.worker()
        for kind in done_before:
            hub.run_next(first, kind)
        with stuck_on_its_run(hub) as holding:
            worker = hub.real_worker()
            hub.outside.wait_for(lambda: blocked_by(hub.database_url, holding), "the worker to wait for the run")

            worker.kill()

        hub.finish()

        hub.settled("polled-out")


def test_a_read_that_kills_its_worker_every_time_ends_failed_and_other_work_goes_on(opens: Opens):
    with opens("polled-copy", "orders-copy") as hub:
        a_poll(hub)
        hub.run_next(hub.worker(), "plan")

        for _ in range(3):
            asked = len(hub.outside.requests("changes"))
            worker = hub.worker(lambda before=asked: len(hub.outside.requests("changes")) > before)
            hub.run_next(worker, "read")
            assert worker.is_dead
            hub.take_over()
        hub.push(1, 2)
        hub.start("polled-copy")
        hub.run_until_quiet(hub.worker())

        assert hub.left() == {"failed tasks": 1}
        assert hub.states("run")[0] == "failed"
        assert hub.outside.records("warehouse") == hub.outside.orders()  # another flow's work
        assert hub.outside.records("polled-out") == hub.outside.orders()  # and its own next poll


def test_a_worker_frozen_as_it_reads_writes_nothing_when_it_wakes(opens: Opens):
    with opens("polled-copy") as hub:
        a_poll(hub)
        hub.outside.hold("changes", most=1)
        worker = hub.real_worker()
        hub.outside.wait_held("changes")
        worker.freeze()
        hub.finish()
        done, sent = hub.states("task"), len(hub.outside.requests("write"))

        worker.wake()
        hub.outside.let_go("changes")
        time.sleep(SETTLES_S)

        hub.settled("polled-out")
        assert (hub.states("task"), len(hub.outside.requests("write"))) == (done, sent)


# -- the way to the database -----------------------------------------------------------------------------


@pytest.fixture
def way(database_url: str) -> Iterator[Relay]:
    """A way to the test's database that the test can cut or silence."""
    given = conninfo_to_dict(database_url)  # the relay listens on 127.0.0.1 and passes on to the database's own address
    with Relay((str(given["host"]), int(str(given["port"])))).running() as relay:
        yield relay


def worker_on(hub: CrashHub, way: Relay) -> RealWorker:
    return hub.real_worker(database_url=make_conninfo(hub.database_url, host="127.0.0.1", port=way.port))


@pytest.mark.parametrize(("flow", "route", "begin", "kind", "moment"), HELD, ids=HELD_IDS)
def test_a_worker_that_can_not_reach_the_database_for_a_moment(  # what it does meanwhile
    opens: Opens, way: Relay, flow: str, route: str, begin: Begins, kind: Kind, moment: Moment
):
    with opens(flow) as hub:
        begin(hub)
        hub.outside.hold(kind, moment, most=1)
        worker_on(hub, way)
        hub.outside.wait_held(kind)

        way.refuse()
        hub.outside.let_go(kind)
        time.sleep(SETTLES_S)  # its answer comes, and it can't write it down
        way.restore()
        hub.finish()  # beside the worker itself, which goes on too

        hub.outside.wait_for(lambda: not hub.left(), "all of it to be done")
        hub.settled(route)


def test_a_worker_whose_connection_is_cut_in_the_middle_of_a_seal(opens: Opens, way: Relay):
    with opens("polled-copy") as hub:
        a_poll(hub)
        first = hub.worker()
        for kind in ("plan", "read"):
            hub.run_next(first, kind)
        with stuck_on_its_run(hub) as holding:
            worker_on(hub, way)
            hub.outside.wait_for(lambda: blocked_by(hub.database_url, holding), "the worker to wait for the run")

            way.cut()

        hub.finish()

        hub.outside.wait_for(lambda: not hub.left(), "all of it to be done")
        hub.settled("polled-out")


def test_a_silence_shorter_than_a_lease_changes_nothing(opens: Opens, way: Relay):
    with opens("polled-copy") as hub:
        a_poll(hub)
        hub.outside.hold("write", "after")
        worker_on(hub, way)
        hub.outside.wait_held("write")

        way.silence()
        hub.outside.let_go("write")
        time.sleep(10)
        way.restore()

        hub.outside.wait_for(lambda: not hub.left(), "the worker to go on by itself")
        hub.settled("polled-out")
        assert len(hub.outside.requests("write")) == 1
