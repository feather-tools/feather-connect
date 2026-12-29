"""A kill around every database write of what is read: an event, a poll, a comparison, a sync by id (fault-tests, T1).

Each test does one piece of work whole, counting its writes, then again for each kill (`crash_kit.kill_around_each_write`):
whatever the moment, another worker finishes it, every change took effect once, the newest last, and nothing is left.
A write added to the product later is covered with no new test.
"""

from itertools import count

import pytest
from crash_kit import Opens, kill_around_each_write, operator

from fcon_server.syncing import SyncAsked, sync_records

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

NO_MASS_DELETE = {"mass_delete_number": "none", "mass_delete_share": "none"}  # any number of deletes goes


def test_an_events_fetch_seal_and_delivery(opens: Opens):
    with opens("orders-copy") as hub:

        def begin() -> None:
            hub.outside.change({"id": 1}, {"id": 2})
            hub.push(1, 2)

        killed = kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))

        assert killed.called_out == 2  # the shop's fetch and the warehouse's write


def test_a_poll_of_several_pages_its_seal_and_its_delivery_of_several_blocks(opens: Opens):
    with opens("polled-copy") as hub:
        hub.set("polled-out", batch_size="2")

        sent: list[int] = []

        def begin() -> None:
            sent.append(len(hub.outside.requests("write")))
            hub.outside.change(*({"id": each} for each in range(1, 6)))
            hub.start("polled-copy")

        def check() -> None:
            hub.settled("polled-out")
            assert len(hub.outside.requests("write")) - sent[-1] <= 3 + 1  # three blocks, one of them sent again

        killed = kill_around_each_write(hub, begin, check)

        assert killed.called_out >= 6  # three pages read, three blocks sent


def test_a_comparison_that_finds_changed_new_and_missing_orders(opens: Opens):
    with opens("orders-copy") as hub:
        hub.set("warehouse", batch_size="2", **NO_MASS_DELETE)
        gone = count(100)

        def begin() -> None:
            going = next(gone)
            hub.outside.change({"id": going})
            hub.push(going)
            hub.run_until_quiet(hub.worker())
            hub.outside.remove(going)
            hub.outside.change(*({"id": each} for each in range(1, 5)))
            hub.start("orders-copy")

        killed = kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))

        assert killed.called_out >= 5  # the list, the question for the missing order, three blocks sent


def test_a_comparison_overtaken_by_an_event_after_its_list(opens: Opens):
    with opens("orders-copy") as hub:
        hub.set("warehouse", batch_size="2")

        def begin() -> None:
            hub.outside.change(*({"id": each} for each in range(1, 4)))
            hub.start("orders-copy")
            reader = hub.worker()
            hub.run_next(reader, "plan")
            hub.run_next(reader, "read")
            reader.close()
            hub.outside.change({"id": 1})
            hub.push(1)

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))


def test_a_sync_by_id(opens: Opens):
    with opens("orders-copy") as hub:

        def begin() -> None:
            hub.outside.change({"id": 1}, {"id": 2})
            sync_records(hub.store, operator(hub), SyncAsked(f"{hub.package}.orders", ["1", "2"]))

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))


def test_a_force_push_of_an_order_nothing_changed(opens: Opens):
    with opens("orders-copy") as hub:
        hub.outside.change({"id": 1})
        hub.push(1)
        hub.run_until_quiet(hub.worker())
        pushes = 0

        def begin() -> None:
            nonlocal pushes
            pushes += 1
            sync_records(hub.store, operator(hub), SyncAsked(f"{hub.package}.orders", ["1"], force=True))

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse", forced=pushes))
