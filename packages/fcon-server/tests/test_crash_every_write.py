"""A kill around every database write of each kind of work, from an event to the warehouse's answer (fault-tests, T1).

Each test does one piece of work whole, counting its writes, then again for each kill (`crash_kit.kill_around_each_write`):
whatever the moment, another worker finishes it, every change took effect once, the newest last, and nothing is left.
A write added to the product later is covered with no new test.
"""

from itertools import count, cycle

import pytest
from crash_kit import CrashHub, Opens, Worker, freeze_around_each_write, kill_around_each_write, operator

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.api.environment import Environment
from fcon_server.budgets import NewLimits, set_limits
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery.deciding import decide
from fcon_server.delivery.operating import reverse
from fcon_server.delivery.parts import Part
from fcon_server.delivery.resending import resend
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
        sent: list[int] = []

        def begin() -> None:
            sent.append(len(hub.outside.requests("write")))
            sync_records(hub.store, operator(hub), SyncAsked(f"{hub.package}.orders", ["1"], force=True))

        def check() -> None:
            hub.settled("warehouse")
            assert len(hub.outside.requests("write")) > sent[-1], "it was never sent"

        kill_around_each_write(hub, begin, check)


def test_a_read_and_a_delivery_that_wait_for_their_budget(opens: Opens):
    with opens("counted-copy") as hub:
        environment, limits = Environment("test"), NewLimits(per_day=2)
        set_limits(hub.store, operator(hub), environment, "shop-api", limits)

        def begin() -> None:
            hub.outside.change(*({"id": each} for each in range(1, 7)))  # three pages, a call each, two calls a day
            hub.start("counted-copy")

        def days_of_work(worker: Worker) -> None:
            for _ in range(4):
                hub.run_until_quiet(worker)
                if worker.is_dead or not hub.left():
                    return
                hub.next_day("shop-api")

        killed = kill_around_each_write(hub, begin, lambda: hub.settled("counted-out"), days_of_work)

        assert killed.called_out >= 3


def test_a_child_that_waits_for_its_parent(opens: Opens):
    with opens("parents-copy", "children-copy") as hub:
        numbers = count(1)

        def begin() -> None:
            each = next(numbers)
            hub.outside.change({"id": each * 10 + 1, "kind": "child", "parent_id": each * 10})
            hub.start("children-copy")
            early = hub.worker()
            hub.run_until_quiet(early)
            early.close()
            hub.outside.change({"id": each * 10, "kind": "parent"})
            hub.start("parents-copy")

        def check() -> None:
            hub.settled()
            for route, kind in (("parents-out", "parent"), ("children-out", "child")):
                there = {key: each for key, each in hub.outside.orders().items() if each["kind"] == kind}
                assert hub.outside.records(route) == there, route

        kill_around_each_write(hub, begin, check)


def test_a_record_that_moves_to_another_slice(opens: Opens):
    with opens("regions-copy") as hub:
        by_region = Dataset(hub.entry("regions"), "id", Scheme((Field("region", "value", "region"),)))
        regions = cycle(("north", "south"))

        def begin() -> None:
            region = next(regions)
            read = start_read(hub.store, hub.tenant, by_region)
            read.add(hub.outside.change({"id": 1, "region": region}, {"id": 2, "region": region}))
            read.seal()

        killed = kill_around_each_write(hub, begin, lambda: hub.settled("regions-out"))

        assert killed.called_out >= 1


def test_a_routes_first_delivery(opens: Opens):
    with opens("orders-copy") as hub:

        def switch(value: str) -> None:
            set_setting(hub.store, operator(hub), f"{hub.package}.warehouse", "on", value, protected=False)

        def begin() -> None:
            switch("off")
            hub.outside.change({"id": 1}, {"id": 2})
            hub.push(1, 2)
            quiet = hub.worker()
            hub.run_until_quiet(quiet)
            quiet.close()
            switch("on")

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))


def test_a_set_aside_record_sent_again(opens: Opens):
    with opens("orders-copy") as hub:

        def begin() -> None:
            hub.outside.refuse("warehouse", 1)
            hub.outside.change({"id": 1})
            hub.push(1)
            refused = hub.worker()
            hub.run_until_quiet(refused)
            refused.close()
            hub.outside.refuse("warehouse")
            [set_aside] = hub.ids(
                "SELECT id FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s AND state = 'open'"
            )
            with hub.store.transaction(hub.tenant) as tx:
                resend(tx, set_aside)

        kill_around_each_write(hub, begin, lambda: hub.settled("warehouse"))


def test_a_reverse(opens: Opens):
    with opens("orders-copy") as hub:
        numbers = count(1)

        def begin() -> None:
            each = next(numbers)
            hub.outside.change({"id": each})
            hub.push(each)
            sender = hub.worker()
            hub.run_until_quiet(sender)
            sender.close()
            applied = hub.ids(
                "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND state = 'applied' ORDER BY created_at, id"
            )
            with hub.store.transaction(hub.tenant) as tx:
                reverse(tx, applied[-1], "the crash test")

        def check() -> None:
            hub.settled("warehouse", orders={})
            undone = [each.key for each in hub.outside.effects() if each.op == "reverse"]
            assert len(undone) == len(set(undone)) == len(hub.outside.orders())

        kill_around_each_write(hub, begin, check)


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
            [hold] = hub.holds_waiting()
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
