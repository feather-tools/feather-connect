"""A kill around every database write of a change that needs approval, and a worker that lives on (fault-tests, T1 and T3).

Each test does one piece of work whole, counting its writes, then again for each kill (`crash_kit.kill_around_each_write`):
whatever the moment, another worker finishes it, every change took effect once, the newest last, and nothing is left.
A write added to the product later is covered with no new test.
"""

import pytest
from crash_kit import CrashHub, Opens, freeze_around_each_write, kill_around_each_write, operator

from fcon_server.delivery.deciding import decide
from fcon_server.delivery.parts import Part

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


def price(hub: CrashHub, *keys: int) -> None:
    """The shop moves the prices of these orders by far more than half, and the events arrive."""
    now = hub.outside.orders()
    hub.outside.change(
        *({"id": each, "price": 1000 if now.get(str(each), {}).get("price") == 10 else 10} for each in keys)
    )
    hub.push(*keys)


def held_prices(hub: CrashHub) -> None:
    """Orders 1 and 2 as the judged route holds them, then a change of both prices that waits for approval."""
    price(hub, 1, 2)
    worker = hub.worker()
    hub.run_until_quiet(worker)
    worker.close()


def test_a_change_that_is_held_for_approval(opens: Opens):
    with opens("orders-judged") as hub:
        held_prices(hub)  # the first of each order, which nothing holds
        before = hub.outside.records("judged")

        def check() -> None:
            hub.settled("judged", orders=before)
            holds = hub.holds_waiting()  # two when a crash mid-seal had the slice seal its events one at a time (#258)
            assert 1 <= len(holds) <= 2, holds
            for hold in holds:
                decide(hub.store, operator(hub), hold, approve=False, reason="the crash test")

        def begin() -> None:
            hub.outside.change({"id": 1, "price": 10, "note": "as it was"})  # judged against what the route holds: 10
            hub.outside.change({"id": 1, "price": 1000}, {"id": 2, "price": 1000})
            hub.push(1, 2)

        kill_around_each_write(hub, begin, check)


@pytest.mark.parametrize("part", [Part(), Part(keys=frozenset({"1"}))], ids=["whole", "in part"])
def test_an_approved_change_is_sent(opens: Opens, part: Part):
    with opens("orders-judged") as hub:
        held_prices(hub)

        def begin() -> None:
            held_prices(hub)
            [hold] = hub.holds_waiting()
            decide(hub.store, operator(hub), hold, part, approve=True, reason="the crash test")

        def check() -> None:
            sent = {"1": hub.outside.orders()["1"]}
            assert hub.outside.records("judged").items() >= sent.items()
            hub.settled()
            for hold in hub.holds_waiting():  # the rest of one approved in part
                decide(hub.store, operator(hub), hold, approve=True, reason="the crash test")
                rest = hub.worker()
                hub.run_until_quiet(rest)
                rest.close()
            hub.settled("judged")

        kill_around_each_write(hub, begin, check)


def test_an_event_whose_worker_loses_the_database_for_a_moment(opens: Opens):
    with opens("orders-copy") as hub:

        def begin() -> None:
            hub.outside.change({"id": 1}, {"id": 2})
            hub.push(1, 2)

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"), lives_on=True)


def test_a_poll_whose_worker_loses_the_database_for_a_moment(opens: Opens):
    with opens("polled-copy") as hub:
        hub.set("polled-out", batch_size="2")

        def begin() -> None:
            hub.outside.change(*({"id": each} for each in range(1, 4)))
            hub.start("polled-copy")

        kill_around_each_write(hub, begin, lambda: hub.settled("polled-out"), lives_on=True)


def test_a_worker_frozen_after_any_write_writes_nothing_that_counts_once_it_wakes(opens: Opens):
    with opens("polled-copy") as hub:

        def begin() -> None:
            hub.outside.change({"id": 1}, {"id": 2})
            hub.start("polled-copy")

        def check() -> None:
            assert hub.outside.records("polled-out") == hub.outside.orders()
            begin()  # one that wakes as it starts to read leaves a read open, which the next poll clears away
            next_one = hub.worker()
            hub.run_until_quiet(next_one)
            next_one.close()
            hub.settled("polled-out")

        assert freeze_around_each_write(hub, begin, check) > 10
