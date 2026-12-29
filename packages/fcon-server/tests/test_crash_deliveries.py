"""A kill around every database write of what is delivered: a budget's wait, parents, slices, reversals (fault-tests, T1).

Each test does one piece of work whole, counting its writes, then again for each kill (`crash_kit.kill_around_each_write`):
whatever the moment, another worker finishes it, every change took effect once, the newest last, and nothing is left.
A write added to the product later is covered with no new test.
"""

from itertools import count, cycle

import pytest
from crash_kit import Opens, Worker, kill_around_each_write, operator

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.api.environment import Environment
from fcon_server.budgets import NewLimits, set_limits
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery.operating import reverse
from fcon_server.delivery.resending import resend

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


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
