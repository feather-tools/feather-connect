"""The records received and sent on in a period (dashboard-pages, design decision 6; R7.9, R7.23).

The periods an address names, in UTC; what was read in one, by dataset, with the unchanged records
of its reads; what became of the deliveries made in it, by route; both together by flow and in all;
and nothing of another day or another tenant.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from data_kit import name_of
from gate_kit import NO_LIMITS, PRICE_MOVES, deliver, new_route, prices, waiting
from gate_kit import Shop as Prices
from overview_kit import Shop, a_shop, declare
from server_kit import DATASET_DEFINITION, Ledger, a_catalog, an_order

from fcon_server.dashboard.counts import Counts, Received, Sent, counts, period_of
from fcon_server.delivery import behind, sending
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

NOW = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 7, tzinfo=UTC)
A_DAY = timedelta(days=1)


@pytest.mark.parametrize(
    ("named", "day", "expected"),
    [
        ("today", "", ("today", MIDNIGHT, NOW)),
        ("24h", "2026-10-18", ("24h", NOW - A_DAY, NOW)),
        ("day", "2026-10-18", ("day", datetime(2026, 10, 18, tzinfo=UTC), datetime(2026, 10, 19, tzinfo=UTC))),
        ("day", "2026-12-07", ("day", MIDNIGHT, NOW)),
        ("day", "2026-12-08", ("day", MIDNIGHT + A_DAY, MIDNIGHT + A_DAY)),  # not begun: nothing to count
        ("day", "not a day", ("today", MIDNIGHT, NOW)),
        ("day", "9999-12-31", ("today", MIDNIGHT, NOW)),
        ("a week", "2026-10-18", ("today", MIDNIGHT, NOW)),
    ],
)
def test_the_period_an_address_names(named: str, day: str, expected: tuple[str, datetime, datetime]):
    period = period_of(named, day, NOW)

    assert (period.named, period.starts_at, period.ends_at) == expected


def test_today_is_the_day_in_utc():
    late = datetime.fromisoformat("2026-12-07T01:00:00+05:30")

    assert period_of("today", "", late).starts_at == datetime(2026, 12, 6, tzinfo=UTC)


def counted(store: Store, tenant: Context, flow: str | None = None, named: str = "24h", day: str = "") -> Counts:
    later = datetime.now(UTC) + timedelta(minutes=1)  # what was made just now is in it
    return counts(store, Caller(tenant, Role.VIEWER), period_of(named, day, later), flow)


def of_route(found: Counts, name: str) -> Sent:
    return next(each.sent for each in found.routes if each.route.endswith(name))


def of_dataset(found: Counts, name: str) -> Received:
    return next(each.received for each in found.datasets if each.dataset.endswith(name))


@pytest.fixture
def shop(store: Store, tenant: Context) -> Shop:
    return a_shop(store, tenant)


@pytest.mark.database
def test_the_records_read_and_what_became_of_them(store: Store, tenant: Context, shop: Shop):
    found = counted(store, tenant)

    assert of_dataset(found, "orders") == Received(new=3)
    assert of_dataset(found, "order-lines") == Received()
    assert of_route(found, "warehouse") == Sent(applied=2, refused=1, still_set_aside=1)
    assert of_route(found, "report-folder") == Sent(waiting=3)
    assert found.received == Received(new=3)
    assert found.sent == Sent(applied=2, refused=1, still_set_aside=1, waiting=3)


@pytest.mark.database
def test_a_flow_counts_its_dataset_and_its_routes(store: Store, tenant: Context, shop: Shop):
    whole = counted(store, tenant)
    report = counted(store, tenant, "shop.daily-report")

    by_flow = {each.flow: (each.received.new, each.sent.applied) for each in whole.flows}
    assert by_flow == {"shop.daily-report": (3, 0), "shop.orders-to-warehouse": (3, 2)}
    assert ([each.flow for each in report.flows], report.routes, report.sent) == (["shop.daily-report"], (), Sent())
    assert report.flow_names == whole.flow_names == ("shop.daily-report", "shop.orders-to-warehouse")


@pytest.mark.database
def test_records_count_on_the_day_they_were_read(store: Store, tenant: Context, shop: Shop):
    found = counted(store, tenant, named="day", day="2026-10-18")

    assert (found.received, found.sent) == (Received(), Sent())


@pytest.mark.database
def test_changed_deleted_and_unchanged_records(store: Store, tenant: Context, warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1), an_order(2)))
    warehouse.seal(an_order(1, amount="20.00"), slices=[{"day": "2026-10-18"}])

    found = counted(store, tenant)

    assert of_dataset(found, "orders") == Received(new=2, changed=1, deleted=1)
    assert of_route(found, "warehouse") == Sent(applied=2, waiting=2)


@pytest.mark.database
def test_a_read_task_counts_the_records_it_found_unchanged(
    store: Store, tenant: Context, shop: Shop, force_task: Callable[..., None]
):
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=shop.flow_id, started_by="hand", start_key="a"))
        task_id = add_task(tx, NewTask("read", shop.flow_id, "1.0", run_id=run_id))
    force_task(tenant, task_id, state="done", records_unchanged=7)

    found = counted(store, tenant)

    assert (of_dataset(found, "orders").unchanged, found.received.unchanged) == (7, 7)


@pytest.mark.database
def test_records_set_aside_as_they_were_read(store: Store, tenant: Context, shop: Shop):
    values = {"block_number": 0, "row_index": 0, "reason_kind": "invalid", "reason": "no amount", "state": "open"}
    with store.transaction(tenant) as tx:
        tx.insert(SET_ASIDE_RECORD, {"dataset_id": shop.lines_id, "key": "9", **values})

    assert of_dataset(counted(store, tenant), "order-lines") == Received(set_aside=1)


@pytest.mark.database
def test_a_failed_deliverys_records_count_as_failed(store: Store, tenant: Context, warehouse: Ledger):
    warehouse.move(warehouse.seal(an_order(1), an_order(2)), "applying", "failed")

    assert of_route(counted(store, tenant), "warehouse") == Sent(failed=2)


@pytest.mark.database
def test_a_delivery_held_for_approval_waits_whole(store: Store, tenant: Context, warehouse: Ledger):
    warehouse.hold_whole(warehouse.seal(an_order(1), an_order(2)))

    assert of_route(counted(store, tenant), "warehouse") == Sent(waiting=2)


@pytest.mark.database
def test_a_change_waiting_behind_an_earlier_one_counts_once(store: Store, tenant: Context):
    route = new_route(store, tenant)({**PRICE_MOVES, **NO_LIMITS})
    shop = Prices(has={"1#0": {"amount": "10.00"}, "2#0": {"amount": "10.00"}})
    deliver(route, shop, *prices(**{"1": "20.00", "2": "10.00"}))  # the price of 1 waits
    later = route.started(route.seal(*prices(**{"1": "21.00", "2": "11.00"})))

    def take_out_the_followers(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, later):
            behind.split_followers(tx, later, sending.block_changes(tx, later, block.number).changes)

    route.run(take_out_the_followers)

    assert waiting(route) == [("1", "price-moves"), ("1", None)]
    assert counted(store, tenant).sent == Sent(applied=1, waiting=3)


@pytest.mark.database
def test_what_the_code_no_longer_declares_counts_in_all(store: Store, tenant: Context, warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1)))
    with store.transaction(tenant) as tx:
        tx.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s")

    found = counted(store, tenant)

    assert (found.flows, found.routes, found.received.new, found.sent.applied) == ((), (), 1, 1)
    [gone] = found.datasets
    assert (gone.dataset, gone.is_in_code) == (name_of(warehouse), False)


@pytest.mark.database
def test_a_flow_with_no_dataset_counts_nothing(store: Store, tenant: Context):
    declare(store, tenant, "bare", {("dataset", "bare.data"): DATASET_DEFINITION, ("flow", "bare.flow"): {}})

    found = counted(store, tenant, "bare.flow")

    assert ([each.received for each in found.flows], found.datasets) == ([Received()], ())


@pytest.mark.database
def test_another_tenants_records_do_not_count(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    other = new_tenant()
    dataset_id, routes = a_catalog(store, other, {"warehouse": {}})
    ledger = Ledger(store, other, dataset_id, routes["warehouse"])
    ledger.apply(ledger.seal(an_order(1)))

    found = counted(store, tenant)

    assert (found.datasets, found.received, found.sent) == ((), Received(), Sent())
