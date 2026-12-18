"""A flow that waits for its datasets: `Ready` and `Delivered`, the mistakes they refuse, and the catalog's `ready` item.

Events-and-readiness, design decision 5: a flow declares what it waits for, per hour or day in a
time zone, optionally split by a partition field of every dataset it names, with a quiet time
for datasets fed by events; a flow that waits has no schedule.
"""

from datetime import timedelta
from typing import Any

import pytest

import fcon_sdk as fc


def refused(code: str, make: Any, *args: Any, **kwargs: Any) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as caught:
        make(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return caught.value


@pytest.fixture
def by_shop(shop: fc.Source) -> fc.Dataset:
    return fc.Dataset(
        "orders", shop, key="order_id", partition=(fc.ByValue("shop"), fc.ByDay("created_at")), change=fc.Full()
    )


@pytest.fixture
def lines_by_shop(shop: fc.Source) -> fc.Dataset:
    return fc.Dataset("lines", shop, key="line_id", partition=fc.ByValue("shop"), change=fc.Full())


def test_a_flow_keeps_what_it_waits_for(by_shop: fc.Dataset, lines_by_shop: fc.Dataset, crm: fc.Destination):
    ready = fc.Ready([by_shop, fc.Delivered(lines_by_shop, route="warehouse")], period="hour", split="shop")

    flow = fc.Flow("daily-report", by_shop, to=[crm], when_ready=ready)

    assert flow.when_ready == ready


def test_a_flow_waits_per_day_in_utc_by_default(orders: fc.Dataset):
    ready = fc.Ready([orders])

    assert (ready.period, ready.time_zone, ready.split, ready.quiet) == ("day", "UTC", None, None)


def test_a_flow_waiting_for_nothing_is_refused():
    refused("ready-for-nothing", fc.Ready, [])


def test_waiting_for_something_not_a_dataset_is_refused():
    error = refused("ready-for-not-a-dataset", fc.Ready, ["shop-flows.orders"])

    assert "Delivered(dataset" in error.fix


@pytest.mark.parametrize("period", ["week", "Day", "", None])
def test_a_period_other_than_hour_or_day_is_refused(orders: fc.Dataset, period: object):
    refused("bad-period", fc.Ready, [orders], period=period)


def test_a_time_zone_the_database_does_not_know_is_refused(orders: fc.Dataset):
    refused("unknown-time-zone", fc.Ready, [orders], time_zone="Europe/Atlantis")


def test_a_split_that_is_not_a_partition_field_of_every_dataset_is_refused(by_shop: fc.Dataset, orders: fc.Dataset):
    error = refused("split-not-a-partition-field", fc.Ready, [by_shop, orders], split="shop")

    assert "orders" in error.message


def test_a_split_on_a_delivered_dataset_is_checked_too(by_shop: fc.Dataset, orders: fc.Dataset):
    refused("split-not-a-partition-field", fc.Ready, [by_shop, fc.Delivered(orders, route="crm")], split="shop")


@pytest.mark.parametrize("quiet", [timedelta(seconds=-1), timedelta(milliseconds=500), 600, "10m"])
def test_a_quiet_time_that_is_not_whole_seconds_from_zero_is_refused(orders: fc.Dataset, quiet: object):
    refused("bad-quiet", fc.Ready, [orders], quiet=quiet)


def test_a_quiet_time_of_zero_is_taken(orders: fc.Dataset):
    assert fc.Ready([orders], quiet=timedelta(0)).quiet == timedelta(0)


def test_delivered_needs_a_dataset():
    refused("ready-for-not-a-dataset", fc.Delivered, "shop-flows.orders", route="crm")


def test_delivered_needs_a_route_name(orders: fc.Dataset):
    refused("bad-name", fc.Delivered, orders, route="Warehouse!")


def test_a_flow_that_waits_and_has_a_schedule_is_refused(orders: fc.Dataset, crm: fc.Destination):
    error = refused(
        "ready-with-schedule",
        fc.Flow,
        "daily-report",
        orders,
        to=[crm],
        schedule="every 1h",
        when_ready=fc.Ready([orders]),
    )

    assert error.where == "flow daily-report"


def test_a_flow_given_something_else_to_wait_for_is_refused(orders: fc.Dataset, crm: fc.Destination):
    refused("not-ready", fc.Flow, "daily-report", orders, to=[crm], when_ready=[orders])


# -- the catalog's ready item ---------------------------------------------------------------------------


def flow_item(*flows: fc.Flow) -> dict[str, Any]:
    datasets = tuple(dict.fromkeys(flow.dataset for flow in flows))
    routes = tuple(route for flow in flows for route in flow.routes)
    written: dict[str, Any] = fc.catalog_definitions(
        fc.Declarations(flows, datasets, routes), package="shop-flows", version="1.0"
    )
    return written["flows"][0]


def test_the_catalog_keeps_what_a_flow_waits_for(by_shop: fc.Dataset, lines_by_shop: fc.Dataset, crm: fc.Destination):
    ready = fc.Ready(
        [by_shop, fc.Delivered(lines_by_shop, route="warehouse")],
        period="day",
        time_zone="Europe/Berlin",
        split="shop",
        quiet=timedelta(minutes=10),
    )

    item = flow_item(fc.Flow("daily-report", by_shop, to=[crm], when_ready=ready))

    assert item["ready"] == {
        "datasets": [
            {"dataset": "shop-flows.orders", "route": None},
            {"dataset": "shop-flows.lines", "route": "shop-flows.warehouse"},
        ],
        "period": "day",
        "time_zone": "Europe/Berlin",
        "split": "shop",
        "quiet": "10m",
    }


def test_a_flow_without_a_quiet_time_has_none_in_the_catalog(orders: fc.Dataset, crm: fc.Destination):
    item = flow_item(fc.Flow("daily-report", orders, to=[crm], when_ready=fc.Ready([orders])))

    assert item["ready"]["quiet"] is None


def test_a_flow_that_does_not_wait_has_no_ready_item_so_its_definitions_are_unchanged(
    orders: fc.Dataset, crm: fc.Destination
):
    assert "ready" not in flow_item(fc.Flow("orders-sync", orders, to=[crm]))
