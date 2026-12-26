"""Fault tests 8, 9, 14, 16 and 18 (newest-version-wins, design § "The fault tests that prove it"): workers and commands.

A worker killed after each of its transactions (8), workers whose clocks disagree (9), two seals of
a slice at the same moment (14), a poll sealed in parts (16), and a `fcon data read` command killed,
slow, or overtaken by a flow (18). The hub, its shop and its workers are `fault_kit`'s.
"""

import threading
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from datetime import timedelta
from functools import partial
from itertools import count
from pathlib import Path

import pytest
from fault_kit import CODE, BackwardsClock, Hub, SkewedClock, Worker, open_hub, order, record_code

from fcon_server.data.reading import Read, ReadSettings, start_read
from fcon_server.data.sealing import lock_partitions
from fcon_server.data.versions import Dataset, ReadInProgressError
from fcon_server.store.clock import Clock
from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDER = 1001
GONE = 1002  # an order the hub holds that the shop no longer has: a comparison's check finds it gone
KILLS = 40  # more transactions than any one task of these tests ends


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    """The package recorded, its flows on, and order 1001 held as "new"."""
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        opened.seal_order(ORDER, "new")
        yield opened


def statuses(hub: Hub, key: int = ORDER) -> list[object]:
    """Each status order `key` had in the hub, oldest first; None while the hub held none."""
    return [each and each["status"] for each in hub.history(key)]


def in_order_of(held: Sequence[object], had: Sequence[object]) -> bool:
    """Whether the hub held its copies in the order the shop had them: none came back after a newer one."""
    places = [had.index(each) for each in held]
    return places == sorted(places)


def the_shop_moves_on(hub: Hub, status: str, had: list[object]) -> None:
    """The shop holds order 1001 as `status` now, noted in `had`; it keeps the order the hub has to check gone."""
    hub.shop.has({str(ORDER): order(ORDER, status)})
    had.append(status)


# 8. A worker killed after each step: the work is done again by another, and nothing older gets in.


def killed_event_seal(hub: Hub, kill_after: int, had: list[object]) -> Worker:
    """Order 1001's event seal, its worker killed after `kill_after` transactions."""
    the_shop_moves_on(hub, f"sealed-{kill_after}", had)
    hub.push(ORDER)
    killer = hub.worker()
    killer.kill_after(killer.transactions + kill_after)
    hub.run_next(killer, "event-seal")
    return killer


def killed_comparison_read(hub: Hub, kill_after: int, had: list[object]) -> Worker:
    """A comparison's read, which lists order 1001 and checks 1002, its worker killed after `kill_after` transactions."""
    hub.seal_order(GONE, "new")
    the_shop_moves_on(hub, f"listed-{kill_after}", had)
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    killer = hub.worker()
    killer.kill_after(kill_after)
    hub.run_next(killer, "read")
    return killer


def killed_comparison_seal(hub: Hub, kill_after: int, had: list[object]) -> Worker:
    """A comparison's seal, its worker killed after `kill_after` transactions."""
    the_shop_moves_on(hub, f"compared-{kill_after}", had)
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    hub.run_next(hub.worker(), "read")
    killer = hub.worker()
    killer.kill_after(kill_after)
    hub.run_next(killer, "seal")
    return killer


def killed_after_each_step(hub: Hub, killed: Callable[[Hub, int, list[object]], Worker]) -> list[object]:
    """Runs the step once for each of its transactions, its worker killed after it; gives what the shop had, in order.

    After each kill the shop moves on and its event comes; another worker takes over once the
    killed one's leases have run out, and the hub's work is run until none is left.
    """
    had: list[object] = ["new"]
    for kill_after in count():
        assert kill_after < KILLS, f"the step ended more than {KILLS} transactions"
        killer = killed(hub, kill_after, had)
        the_shop_moves_on(hub, f"after-{kill_after}", had)
        hub.push(ORDER)
        hub.take_over()
        hub.run_until_quiet(hub.worker())
        if not killer.killed:
            return had
    raise AssertionError("unreachable")


@pytest.mark.parametrize(
    "killed",
    [
        killed_event_seal,
        killed_comparison_read,
        pytest.param(
            killed_comparison_seal,
            marks=pytest.mark.xfail(
                strict=True,
                reason="task 3.9: one open seal task of each kind per slice (today a killed comparison seal is never"
                " returned beside a queued event seal, which then loops)",
            ),
        ),
    ],
    ids=["event-seal", "comparison-read", "comparison-seal"],
)
def test_08_work_killed_after_any_step_is_done_again_and_nothing_older_gets_in(
    hub: Hub, killed: Callable[[Hub, int, list[object]], Worker]
):
    had = killed_after_each_step(hub, killed)

    assert (hub.kept(ORDER) or {}).get("status") == had[-1]
    assert in_order_of(statuses(hub), had)


# 9. The workers' clocks an hour apart, and one running backwards: the same results.

CLOCKS = {
    "an-hour-ahead": lambda: SkewedClock(timedelta(hours=1)),
    "an-hour-behind": lambda: SkewedClock(timedelta(hours=-1)),
    "running-backwards": BackwardsClock,
}


@pytest.mark.parametrize("clock", list(CLOCKS.values()), ids=list(CLOCKS))
def test_09_events_sealed_by_workers_whose_clocks_disagree_keep_the_shops_order(hub: Hub, clock: Callable[[], Clock]):
    had: list[object] = ["new"]
    workers = [hub.worker(clock()), hub.worker()]
    for turn in range(4):
        the_shop_moves_on(hub, f"turn-{turn}", had)
        hub.push(ORDER)
        hub.run_next(workers[turn % 2], "event-seal")

    assert statuses(hub) == had


@pytest.mark.parametrize("clock", list(CLOCKS.values()), ids=list(CLOCKS))
@pytest.mark.xfail(strict=True, reason="task 3.9: events sealed beside a comparison of their slice")
def test_09_a_comparison_overlapped_by_an_event_gives_the_same_result_whatever_the_workers_clocks(
    hub: Hub, clock: Callable[[], Clock]
):
    hub.shop.has({str(ORDER): order(ORDER, "paid")})
    hub.shop.hold("list")
    hub.start_comparison()
    comparing = hub.worker(clock())
    hub.run_next(comparing, "plan")
    reading = hub.background(lambda: hub.run_next(comparing, "read"))
    hub.shop.wait_asked("list")
    hub.shop.has({str(ORDER): order(ORDER, "shipped")})
    hub.push(ORDER)
    hub.run_next(hub.worker(), "event-seal")
    hub.shop.let_go("list")
    reading.join()
    hub.run_next(comparing, "seal")
    hub.run_until_quiet(hub.worker(clock()))

    assert statuses(hub) == ["new", "shipped"]


def command_read(store: Store, tenant: Context, hub: Hub) -> Read:
    """A `fcon data read` of the notes dataset, which no flow reads, as the command starts it: its slice held."""
    return start_read(store, tenant, Dataset(hub.entry("notes"), "id"), [{}])


def test_09_a_commands_read_by_a_clock_an_hour_behind_still_holds_its_slice(hub: Hub):
    behind = hub.worker(SkewedClock(timedelta(hours=-1)))
    command_read(behind.store, hub.tenant, hub).add([{"id": 1}])

    with pytest.raises(ReadInProgressError):
        command_read(hub.store, hub.tenant, hub)


# 14. A comparison's seal and an event seal of one slice at the same moment, both ways round.


@contextmanager
def slice_locked(hub: Hub) -> Generator[None]:
    """The orders' slice's sealing lock held by another transaction while the block runs."""
    locked, done = threading.Event(), threading.Event()
    partition_id = hub.partition("orders")

    def hold() -> None:
        with hub.store.transaction(hub.tenant) as tx:
            lock_partitions(tx, [partition_id])
            locked.set()
            done.wait(20)

    holder = hub.background(hold)
    locked.wait(20)
    try:
        yield
    finally:
        done.set()
        holder.join()


@pytest.mark.parametrize("comparison_first", [True, False], ids=["comparison-first", "event-seal-first"])
@pytest.mark.xfail(strict=True, reason="task 3.9: events sealed beside a comparison of their slice")
def test_14_a_comparisons_seal_and_an_event_seal_at_the_same_moment_both_end_done(hub: Hub, comparison_first: bool):
    hub.shop.has({str(ORDER): order(ORDER, "paid")})
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    hub.run_next(hub.worker(), "read")
    hub.shop.has({str(ORDER): order(ORDER, "shipped")})
    hub.push(ORDER)
    seals = [lambda: hub.run_next(hub.worker(), "seal"), lambda: hub.run_next(hub.worker(), "event-seal")]

    with slice_locked(hub):  # both wait for the slice's lock, then go at once
        steps = [hub.background(each) for each in (seals if comparison_first else seals[::-1])]
    for step in steps:
        step.join()

    assert hub.task_states("seal")[-2:] == ["done", "done"]


# 16. A poll sealed in parts, with another read of its slice waiting for the lock.


@pytest.mark.xfail(strict=True, reason="task 3.5: a read holds its slice from its start to its last seal")
def test_16_a_poll_sealed_in_parts_keeps_another_read_of_its_slice_out_between_its_parts(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
):
    """The other read is a command's: a second run of the flow, or another flow's, plans no read while this one's seal is open."""
    monkeypatch.setattr("fcon_server.worker.reads.start_read", partial(start_read, settings=ReadSettings(seal_every=1)))
    hub.shop.has({str(key): order(key, "new") for key in (1, 2, 3)})
    hub.shop.hold("page")
    hub.start_poll()
    hub.run_next(hub.worker(), "plan")
    hub.background(lambda: hub.run_next(hub.worker(), "read"))
    hub.shop.wait_asked("page", 1)
    hub.shop.let_go("page", 1)
    hub.shop.wait_asked("page", 2)  # its first part is sealed: the host asks for page 2 once block 1 is answered

    with pytest.raises(ReadInProgressError):
        start_read(hub.store, hub.tenant, Dataset(hub.entry("pages"), "id"), [{}])


# 18. A command killed mid-read; a slow command that lost its slice; a command over a dataset a flow came to read.


def test_18_a_read_meeting_a_killed_commands_slice_waits_while_its_lease_runs(hub: Hub):
    killed = hub.worker()
    command_read(killed.store, hub.tenant, hub).add([{"id": 1}])
    killed.kill_after(0)  # it writes nothing more

    with pytest.raises(ReadInProgressError):
        command_read(hub.store, hub.tenant, hub)


@pytest.mark.xfail(strict=True, reason="task 3.5: a killed command's slice is freed once its lease has run out")
def test_18_a_read_meeting_a_killed_commands_slice_goes_on_once_its_lease_has_run_out(hub: Hub):
    killed = hub.worker()
    command_read(killed.store, hub.tenant, hub).add([{"id": 1}])
    killed.kill_after(0)
    hub.take_over()  # its lease has run out

    command_read(hub.store, hub.tenant, hub).add([{"id": 2}])

    assert hub.open_versions("notes") == 1


@pytest.mark.xfail(strict=True, reason="task 3.5: a command that lost its slice stops")
def test_18_a_slow_command_that_lost_its_slice_writes_nothing_more(hub: Hub):
    slow = command_read(hub.store, hub.tenant, hub)
    slow.add([{"id": 1}])
    hub.take_over()  # its lease ran out while it was slow
    command_read(hub.store, hub.tenant, hub).add([{"id": 2}])

    with pytest.raises(ReadInProgressError, match="another read took the slice over: read again"):
        slow.add([{"id": 3}])


@pytest.mark.xfail(strict=True, reason="task 3.15: `fcon data read` refused at its seal for a dataset a flow reads")
def test_18_a_command_over_a_dataset_a_flow_came_to_read_meanwhile_is_refused_at_its_seal(hub: Hub, tmp_path: Path):
    command = command_read(hub.store, hub.tenant, hub)
    command.add([{"id": 1}])
    reads_notes = CODE + 'notes_flow = fc.Flow("notes-copy", notes, to=[MemoryDestination("notes-out")])\n'
    record_code(hub.store, hub.tenant, tmp_path / "2.0", hub.package, "2.0", reads_notes)  # a flow reads notes now

    with pytest.raises(Exception, match="run the flow instead"):
        command.seal()
