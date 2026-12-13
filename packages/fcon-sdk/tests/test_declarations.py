"""Declarations: `Dataset`, `Route`, `ParentRoute` and `Flow`, and every mistake they refuse (spec: flow-library; design decisions 3 and 5)."""

from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.core.partitions import Field
from fcon_sdk.core.shape import ShapeField


def refused(code: str, make: Any, *args: Any, **kwargs: Any) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as caught:
        make(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return caught.value


# -- datasets ---------------------------------------------------------------------------------------


def test_a_dataset_keeps_its_scheme_from_its_partitions(shop: fc.Source):
    orders = fc.Dataset(
        "orders",
        shop,
        key="order_id",
        partition=(fc.ByValue("shop"), fc.ByDay("created_at", "Europe/Berlin")),
        change=fc.Cursor("updated_at"),
    )

    assert orders.scheme.fields == (Field("shop", "value", "shop"), Field("day", "day", "created_at"))
    assert orders.scheme.time_zone == "Europe/Berlin"
    assert orders.key_field == "order_id"


def test_a_dataset_with_no_partition_has_one_slice(shop: fc.Source):
    assert fc.Dataset("orders", shop, key="order_id", change=fc.Full()).scheme.fields == ()


def test_a_dataset_without_a_key_says_to_name_the_field_that_identifies_a_record(shop: fc.Source):
    error = refused("dataset-without-key", fc.Dataset, "orders", shop, change=fc.Full())

    assert error.message == "the dataset orders has no key"
    assert error.fix.startswith("Name the field that identifies a record")
    assert error.where == "dataset orders"
    assert str(error) == f"dataset orders: the dataset orders has no key. {error.fix}"


def test_a_dataset_must_say_how_change_is_found(shop: fc.Source):
    refused("dataset-without-change", fc.Dataset, "orders", shop, key="order_id")


def test_a_dataset_needs_a_source():
    refused("not-a-source", fc.Dataset, "orders", "shop.orders", key="order_id", change=fc.Full())


@pytest.mark.parametrize("name", ["Orders", "1orders", "orders.daily", "", "o" * 65, 12])
def test_a_name_the_catalog_cannot_take_is_refused(shop: fc.Source, name: object):
    error = refused("bad-name", fc.Dataset, name, shop, key="order_id", change=fc.Full())

    assert "a letter, then up to 63" in error.fix


def test_a_pushed_dataset_is_split_by_four_buckets_of_its_key(shop: fc.Source):
    events = fc.Dataset("order-events", shop, key="order_id", change=fc.Events())

    assert events.scheme.fields == (Field("bucket", "bucket", buckets=4),)


def test_a_pushed_dataset_may_choose_its_buckets(shop: fc.Source):
    events = fc.Dataset("order-events", shop, key="order_id", change=fc.Events(), partition=fc.ByKeyHash(16))

    assert events.scheme.fields == (Field("bucket", "bucket", buckets=16),)


def test_a_pushed_dataset_split_by_day_is_refused(shop: fc.Source):
    refused("pushed-dataset-split", fc.Dataset, "e", shop, key="order_id", change=fc.Events(), partition=fc.ByDay("at"))


def test_a_declared_shape_is_kept_as_plain_data(shop: fc.Source):
    orders = fc.Dataset("orders", shop, key="order_id", change=fc.Full(), shape={"order_id": int, "note": str | None})

    assert orders.declared_shape == (ShapeField("order_id", "integer"), ShapeField("note", "text", optional=True))


def test_a_dataset_without_a_shape_has_none(shop: fc.Source):
    assert fc.Dataset("orders", shop, key="order_id", change=fc.Full()).declared_shape is None


def test_a_shape_of_a_type_it_cannot_check_is_refused(shop: fc.Source):
    error = refused("bad-shape", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), shape={"tags": set})

    assert "tags" in error.message


def test_an_unknown_on_invalid_is_refused(shop: fc.Source):
    refused("bad-on-invalid", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), on_invalid="drop")


def test_a_dataset_renamed_from_itself_is_refused(shop: fc.Source):
    refused("renamed-from-itself", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), renamed_from="orders")


def test_a_dataset_renamed_from_a_bad_name_is_refused(shop: fc.Source):
    refused("bad-name", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), renamed_from="Old Orders")


def test_a_rename_is_kept(shop: fc.Source):
    assert fc.Dataset("sales", shop, key="order_id", change=fc.Full(), renamed_from="orders").renamed_from == "orders"


def test_the_key_cannot_be_left_out_of_the_fingerprint(shop: fc.Source):
    kwargs = {"key": "order_id", "change": fc.Full(), "fingerprint_exclude": ("order_id",)}

    refused("key-not-fingerprinted", fc.Dataset, "orders", shop, **kwargs)


@pytest.mark.parametrize("version", [0, True, "2"])
def test_a_transform_version_below_one_is_refused(shop: fc.Source, version: object):
    refused("bad-transform-version", fc.Dataset, "orders", shop, key="o", change=fc.Full(), transform_version=version)


def test_dataset_transforms_are_kept_in_order(orders: fc.Dataset):
    @orders.transform
    def clean(change: fc.SourceChange, ctx: fc.Context) -> fc.SourceChange:
        return change

    @orders.transform
    def drop_tests(change: fc.SourceChange, ctx: fc.Context) -> fc.SkipType:
        return fc.Skip

    assert orders.transforms == [clean, drop_tests]


# -- routes ---------------------------------------------------------------------------------------


def test_a_route_is_named_after_its_destination(crm: fc.Destination):
    assert fc.Route(crm).name == "crm"


def test_a_route_may_have_its_own_name(crm: fc.Destination):
    assert fc.Route(crm, name="crm-eu").local_name == "crm-eu"


def test_a_route_needs_a_destination():
    refused("not-a-destination", fc.Route, "crm")


def test_a_destination_that_does_not_say_how_it_is_repeat_safe_is_refused():
    class Careless(fc.Destination):
        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    error = refused("not-repeat-safe", fc.Route, Careless("careless"))

    assert "update_by_key" in error.fix


def test_a_searching_destination_without_find_is_refused():
    class Searching(fc.Destination):
        repeat_safe = "search_first"

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("search-first-without-find", fc.Route, Searching("api"))


def test_a_destination_that_does_deletes_some_other_way_is_refused():
    class Erasing(fc.Destination):
        repeat_safe = "update_by_key"
        deletes = "erase"  # pyright: ignore[reportAssignmentType] - what the test gives

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("bad-deletes", fc.Route, Erasing("erp"))


def test_a_destination_that_cannot_write_is_refused():
    class Silent(fc.Destination):
        repeat_safe = "update_by_key"

    refused("cannot-write", fc.Route, Silent("silent"))


def test_a_destination_without_a_name_is_refused():
    class Nameless(fc.Destination):
        repeat_safe = "update_by_key"

        def __init__(self) -> None:
            """Forgets to call the base's __init__."""

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("destination-without-name", fc.Route, Nameless())


def test_a_nameless_destination_may_still_have_a_named_route():
    class Nameless(fc.Destination):
        repeat_safe = "update_by_key"

        def __init__(self) -> None:
            """Forgets to call the base's __init__."""

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    assert fc.Route(Nameless(), name="erp").name == "erp"


def test_an_unknown_write_mode_is_refused(crm: fc.Destination):
    refused("bad-write-mode", fc.Route, crm, write_mode="merge")


def test_an_appending_route_needs_a_dedupe_key(crm: fc.Destination):
    refused("dedupe-key", fc.Route, crm, write_mode="append")


def test_only_an_appending_route_takes_a_dedupe_key(crm: fc.Destination):
    refused("dedupe-key", fc.Route, crm, dedupe_key="event_id")


def test_an_appending_route_keeps_its_dedupe_key(crm: fc.Destination):
    assert fc.Route(crm, write_mode="append", dedupe_key="event_id").dedupe_key == "event_id"


def test_a_route_renamed_from_itself_is_refused(crm: fc.Destination):
    refused("renamed-from-itself", fc.Route, crm, renamed_from="crm")


def test_route_transforms_are_kept_in_order(crm: fc.Destination):
    route = fc.Route(crm)

    @route.transform
    def to_crm(change: fc.Change, ctx: fc.Context) -> fc.Change:
        return change

    assert route.transforms == [to_crm]


def test_route_table_transforms_are_kept_in_order(crm: fc.Destination):
    route = fc.Route(crm)

    @route.transform_table
    def whole_totals(table: object, ctx: fc.Context) -> object:
        return table

    assert route.table_transforms == [whole_totals]


def test_a_parent_route_names_the_parent_dataset_route_and_link(orders: fc.Dataset, crm: fc.Destination):
    route = fc.Route(crm, name="lines-to-crm", parent=fc.ParentRoute(orders, "crm", "order_id"))

    assert route.parent == fc.ParentRoute(orders, "crm", "order_id")


# -- flows ----------------------------------------------------------------------------------------


def test_a_flow_wraps_each_destination_in_a_route(orders: fc.Dataset, crm: fc.Destination, warehouse: fc.Destination):
    flow = fc.Flow("orders-sync", orders, to=[warehouse, fc.Route(crm, write_mode="upsert")], schedule="*/15 * * * *")

    assert [route.name for route in flow.routes] == ["dw", "crm"]
    assert flow.route("crm").destination is crm


def test_a_flow_with_an_interval_schedule_is_taken(orders: fc.Dataset, crm: fc.Destination):
    assert fc.Flow("orders-sync", orders, to=[crm], schedule="every 15m").schedule == "every 15m"


def test_a_flow_whose_schedule_is_not_one_is_refused(orders: fc.Dataset, crm: fc.Destination):
    error = refused("bad-schedule", fc.Flow, "orders-sync", orders, to=[crm], schedule="daily")

    assert "every 15m" in error.fix


def test_a_flow_on_an_interval_under_a_minute_is_refused_as_coming_later(orders: fc.Dataset, crm: fc.Destination):
    error = refused("schedule-too-short", fc.Flow, "orders-sync", orders, to=[crm], schedule="every 30s")

    assert "intervals under a minute come later" in error.message


def test_a_flow_without_routes_is_refused(orders: fc.Dataset):
    refused("flow-without-routes", fc.Flow, "orders-sync", orders, to=[])


def test_a_flow_needs_a_dataset(crm: fc.Destination):
    refused("not-a-dataset", fc.Flow, "orders-sync", "orders", to=[crm])


def test_two_routes_of_one_flow_with_one_name_are_refused(orders: fc.Dataset, crm: fc.Destination):
    error = refused("route-named-twice", fc.Flow, "orders-sync", orders, to=[crm, crm])

    assert "name=" in error.fix


def test_asking_a_flow_for_a_route_it_has_not_says_which_it_has(orders: fc.Dataset, crm: fc.Destination):
    flow = fc.Flow("orders-sync", orders, to=[crm])

    error = refused("no-such-route", flow.route, "erp")

    assert error.fix == "Use one of: crm."


def test_a_flow_on_an_interval_over_366_days_is_refused(orders: fc.Dataset, crm: fc.Destination):
    error = refused("schedule-too-long", fc.Flow, "orders-sync", orders, to=[crm], schedule="every 400d")

    assert "intervals over 366 days are not taken" in error.message
