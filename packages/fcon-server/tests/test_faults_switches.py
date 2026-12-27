"""Fault test 17 (newest-version-wins, design decisions 3 and 6): definitions that change under the reads.

An event stored with its record under a version whose source can't fetch is fetched once a version
that can is in force; and a schedule cleared while its comparison is open still lets no older copy
win. The hub, its shop and its workers are `fault_kit`'s.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fault_kit import CODE, Hub, open_hub, order

from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDER = 1001
WITHOUT_FETCH = CODE.replace(
    'orders = fc.Dataset("orders", source=Shop(),',
    'class Pushed(fc.Source):\n    pass\n\n\norders = fc.Dataset("orders", source=Pushed(),',
).replace(
    'to=[fc.Route(Till("till"), approval=prices)], schedule="0 2 * * *")',
    'to=[fc.Route(Till("till"), approval=prices)])',
)


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        yield opened


def test_17_an_event_stored_with_its_record_before_fetch_came_in_is_fetched(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
):
    with open_hub(store, store_source, tenant, database_url, tmp_path, code=WITHOUT_FETCH) as hub:
        with store.transaction(tenant) as tx:  # kept with its record: the version in force can't fetch
            dataset = pushed_dataset(tx, f"{hub.package}.orders")
            store_events(tx, dataset, [Event("evt-sent", record=order(ORDER, "as-sent"))])
        hub.record("2.0", CODE)  # the version in force fetches now
        hub.shop.has({str(ORDER): order(ORDER, "as-fetched")})

        hub.run_until_quiet(hub.worker())

        assert (hub.kept(ORDER) or {}).get("status") == "as-fetched"


def test_17_a_seal_begun_before_fetch_came_in_seals_no_event_record_after(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
):
    with open_hub(store, store_source, tenant, database_url, tmp_path, code=WITHOUT_FETCH) as hub:
        with store.transaction(tenant) as tx:  # kept with its record: the version in force can't fetch
            dataset = pushed_dataset(tx, f"{hub.package}.orders")
            store_events(tx, dataset, [Event("evt-sent", record=order(ORDER, "as-sent"))])
        old = hub.worker()
        old.pause_after(3)  # its slice, its clean-up, and the version in force looked up: it can't fetch
        sealing = hub.background(lambda: hub.run_next(old, "event-seal"))
        old.wait_paused()
        hub.record("2.0", CODE)  # the version in force fetches now, and the shop has moved on
        hub.shop.has({str(ORDER): order(ORDER, "as-fetched")})
        hub.start_comparison(version="2.0")
        for kind in ("plan", "read", "seal"):
            hub.run_next(hub.worker(), kind)
        hub.shop.has({str(ORDER): order(ORDER, "as-fetched-later")})  # so only a fetch of the event's key finds it
        fetched_before = len(hub.shop.asked("fetch"))

        old.go_on()
        sealing.join()
        hub.run_until_quiet(hub.worker())

        fetched = [key for keys in hub.shop.asked("fetch")[fetched_before:] for key in keys or []]
        history = [(each or {}).get("status") for each in hub.history(ORDER)]
        # review 2, test 2: the event is handed back and fetched by the next seal, not dropped
        assert (history, str(ORDER) in fetched, hub.events_waiting(ORDER)) == (
            ["as-fetched", "as-fetched-later"],
            True,
            0,
        )


def test_17_a_schedule_cleared_while_its_comparison_is_open_still_lets_no_older_copy_win(hub: Hub):
    hub.seal_order(ORDER, "new", amount=10)
    hub.shop.has({str(ORDER): order(ORDER, "new", amount=12)})
    hub.shop.hold("list")
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    reading = hub.background(lambda: hub.run_next(hub.worker(), "read"))
    hub.shop.wait_asked("list")
    hub.set("orders-copy", "schedule", "none")  # the operator clears the schedule meanwhile
    hub.shop.has({str(ORDER): order(ORDER, "new", amount=10)})
    hub.push(ORDER)
    hub.run_next(hub.worker(), "event-seal")  # unchanged: its tickets are noted all the same

    hub.shop.let_go("list")
    reading.join()
    hub.run_until_quiet(hub.worker())

    assert [each and each.get("amount") for each in hub.history(ORDER)] == [10]
