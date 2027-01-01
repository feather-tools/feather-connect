"""Declarations: `Dataset`, `Route`, `ParentRoute` and `Flow`, and every mistake they refuse (spec: flow-library; design decisions 3 and 5)."""

import copy
from typing import Any, cast

import pytest

import fcon_sdk as fc
from fcon_sdk.change_detection import ChangeDetection
from fcon_sdk.connectors import WriteMode
from fcon_sdk.core.partitions import Field
from fcon_sdk.core.shape import ShapeField
from fcon_sdk.partitioning import Split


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


def test_a_dataset_budget_that_cannot_be_a_name_is_refused(shop: fc.Source):
    refused("bad-name", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), budget="Shop API")


def test_a_rename_is_kept(shop: fc.Source):
    assert fc.Dataset("sales", shop, key="order_id", change=fc.Full(), renamed_from="orders").renamed_from == "orders"


def test_the_key_cannot_be_left_out_of_the_fingerprint(shop: fc.Source):
    kwargs = {"key": "order_id", "change": fc.Full(), "fingerprint_exclude": ("order_id",)}

    refused("key-not-fingerprinted", fc.Dataset, "orders", shop, **kwargs)


def test_dataset_transforms_are_kept_in_order(orders: fc.Dataset):
    @orders.transform
    def clean(change: fc.SourceChange, ctx: fc.Context) -> fc.SourceChange:
        return change

    @orders.transform
    def drop_tests(change: fc.SourceChange, ctx: fc.Context) -> fc.SkipType:
        return fc.Skip

    assert orders.transforms == [clean, drop_tests]


# -- several triggers on one polled dataset (issue 207, design decision 1) ---------------------------

NIGHTLY = fc.Compare("0 2 * * *")


@pytest.mark.parametrize("split", [None, fc.ByKeyHash(8)])
def test_a_polled_dataset_with_webhooks_and_a_comparison_is_unsplit_or_split_by_its_keys_hash(
    shop: fc.Source, split: Split | None
):
    orders = fc.Dataset(
        "orders",
        shop,
        key="order_id",
        change=fc.Cursor("updated_at"),
        pushes=fc.Events(),
        compare=NIGHTLY,
        partition=split,
    )

    assert (orders.pushes, orders.compare) == (fc.Events(), NIGHTLY)


@pytest.mark.parametrize("split", [fc.ByValue("shop"), fc.ByDay("created_at"), fc.ByMonth("created_at")])
@pytest.mark.parametrize("trigger", [{"pushes": fc.Events()}, {"compare": NIGHTLY}])
def test_webhooks_or_a_comparison_on_a_dataset_split_by_a_value_a_day_or_a_month_are_refused(
    shop: fc.Source, split: Split, trigger: dict[str, object]
):
    """A record could move between slices there: left for a later change (the owner, 29-Dec-2026)."""
    error = refused(
        "triggers-on-split",
        fc.Dataset,
        "orders",
        shop,
        key="order_id",
        change=fc.Cursor("updated_at"),
        partition=split,
        **trigger,
    )

    assert (error.message, error.fix) == (
        "webhooks and a comparison go on a dataset split by its key's hash only",
        "Leave partition out, or give ByKeyHash(buckets), or take pushes= and compare= away.",
    )


def test_a_dataset_has_no_webhooks_or_comparison_of_its_own_by_default(shop: fc.Source):
    orders = fc.Dataset("orders", shop, key="order_id", change=fc.Cursor("updated_at"))

    assert (orders.pushes, orders.compare) == (None, None)


@pytest.mark.parametrize(
    ("change", "trigger"), [(fc.Events(), {"pushes": fc.Events()}), (fc.Full(), {"compare": NIGHTLY})]
)
def test_a_second_trigger_beside_a_change_that_is_not_a_cursor_is_refused(
    shop: fc.Source, change: ChangeDetection, trigger: dict[str, object]
):
    error = refused("trigger-without-cursor", fc.Dataset, "orders", shop, key="order_id", change=change, **trigger)

    assert error.fix.startswith("Give change=Cursor(")


def test_a_trigger_beside_a_pushed_dataset_is_refused_saying_it_already_takes_events(shop: fc.Source):
    error = refused(
        "trigger-without-cursor", fc.Dataset, "orders", shop, key="order_id", change=fc.Events(), compare=NIGHTLY
    )

    assert "a pushed dataset already takes events; its full comparison is its flow's schedule" in error.message


def test_a_trigger_beside_a_full_read_is_refused_saying_it_already_compares(shop: fc.Source):
    error = refused(
        "trigger-without-cursor", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), pushes=fc.Events()
    )

    assert "a full read already compares in full" in error.message


def test_a_second_trigger_on_a_dataset_read_from_a_table_is_refused(shop: fc.Source, crm: fc.Destination):
    refused(
        "trigger-on-table",
        fc.Dataset,
        "sales",
        stores(shop, crm),
        key="sale_id",
        change=fc.Cursor("updated_at"),
        compare=NIGHTLY,
    )


@pytest.mark.parametrize("trigger", [{"pushes": NIGHTLY}, {"compare": fc.Events()}, {"compare": "0 2 * * *"}])
def test_a_trigger_of_the_wrong_kind_is_refused(shop: fc.Source, trigger: dict[str, object]):
    refused("bad-trigger", fc.Dataset, "orders", shop, key="order_id", change=fc.Cursor("updated_at"), **trigger)


# -- routes ---------------------------------------------------------------------------------------


def test_a_route_is_named_after_its_destination(crm: fc.Destination):
    assert fc.Route(crm).name == "crm"


def test_a_route_may_have_its_own_name(crm: fc.Destination):
    assert fc.Route(crm, name="crm-eu").local_name == "crm-eu"


def test_a_route_needs_a_destination():
    refused("not-a-destination", fc.Route, "crm")


def test_a_destination_that_does_not_say_how_it_is_repeat_safe_is_refused():
    class Careless(fc.Destination):
        write_mode = "upsert"

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    error = refused("not-repeat-safe", fc.Route, Careless("careless"))

    assert "update_by_key" in error.fix


def test_a_searching_destination_without_find_is_refused():
    class Searching(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "search_first"

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("search-first-without-find", fc.Route, Searching("api"))


def test_a_destination_that_does_deletes_some_other_way_is_refused():
    class Erasing(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "update_by_key"
        deletes = "erase"  # pyright: ignore[reportAssignmentType] - what the test gives

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("bad-deletes", fc.Route, Erasing("erp"))


def test_a_destination_whose_own_deletes_are_some_other_way_is_refused(crm: fc.Destination):
    crm.deletes = "erase"  # pyright: ignore[reportAttributeAccessIssue] - what the test gives

    refused("bad-deletes", fc.Route, crm)


def test_a_destination_that_cannot_write_is_refused():
    class Silent(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "update_by_key"

    refused("cannot-write", fc.Route, Silent("silent"))


def test_a_destination_without_a_name_is_refused():
    class Nameless(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "update_by_key"

        def __init__(self) -> None:
            """Forgets to call the base's __init__."""

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    refused("destination-without-name", fc.Route, Nameless())


def test_a_nameless_destination_may_still_have_a_named_route():
    class Nameless(fc.Destination):
        write_mode = "upsert"
        repeat_safe = "update_by_key"

        def __init__(self) -> None:
            """Forgets to call the base's __init__."""

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    assert fc.Route(Nameless(), name="erp").name == "erp"


def test_a_destination_that_does_not_say_how_it_writes_is_refused_saying_what_to_set():
    class Silent(fc.Destination):
        repeat_safe = "update_by_key"

        def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
            return fc.Outcome("applied")

    error = refused("no-write-mode", fc.Route, Silent("silent"))

    assert (error.where, error.message) == ("destination silent", "Silent does not say how it writes")
    assert error.fix == "Set write_mode to one of upsert, replace_slice, append."


def test_a_destination_with_an_unknown_write_mode_is_refused(crm: fc.Destination):
    crm.write_mode = cast(WriteMode, "merge")

    refused("no-write-mode", fc.Route, crm)


def test_a_route_takes_all_but_its_destination_name_and_parent_by_name(crm: fc.Destination):
    with pytest.raises(TypeError):
        fc.Route(crm, "crm", None, "upsert")  # pyright: ignore[reportCallIssue]  # an old call's write mode


@pytest.mark.parametrize("mode", ["upsert", "replace_slice", "append"])
def test_a_route_writes_as_its_destination_says(crm: fc.Destination, mode: WriteMode):
    crm.write_mode = mode

    assert fc.Route(crm).write_mode == mode


def test_a_route_renamed_from_itself_is_refused(crm: fc.Destination):
    refused("renamed-from-itself", fc.Route, crm, renamed_from="crm")


def test_a_budget_named_with_an_underscore_is_refused_as_the_server_refuses_it(shop: fc.Source, crm: fc.Destination):
    """Codex round 1, level 2: else every call through it fails on the server's rule for a budget's name."""
    refused("bad-name", fc.Dataset, "orders", shop, key="order_id", change=fc.Full(), budget="shop_api")
    refused("bad-name", fc.Route, crm, budget="shop_api")


def test_a_route_keeps_the_budget_it_writes_through(crm: fc.Destination):
    assert fc.Route(crm, budget="shop-api").budget == "shop-api"


def test_a_route_budget_that_cannot_be_a_name_is_refused(crm: fc.Destination):
    refused("bad-name", fc.Route, crm, budget="Shop API")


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
    flow = fc.Flow("orders-sync", orders, to=[warehouse, fc.Route(crm)], schedule="*/15 * * * *")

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


# -- slice tables (issue 94, design decisions 1 and 4) ------------------------------------------------


def stores(shop: fc.Source, crm: fc.Destination, **row: Any) -> fc.Slices:
    second: dict[str, Any] = {"source": shop, "destination": crm} | row
    return fc.Slices(
        "store",
        [fc.Slice("store-01", source=shop, destination=crm, schedule="5 * * * *"), fc.Slice("store-02", **second)],
    )


def test_a_dataset_read_from_a_table_is_split_by_its_field(shop: fc.Source, crm: fc.Destination):
    sales = fc.Dataset("sales", stores(shop, crm), key="sale_id", change=fc.Full())

    assert sales.scheme.fields == (Field("store", "value", "store"),)


def test_a_dataset_read_from_a_table_reads_each_row_through_its_source(shop: fc.Source, crm: fc.Destination):
    other = copy.copy(shop)
    sales = fc.Dataset("sales", stores(shop, crm, source=other), key="sale_id", change=fc.Full())

    assert sales.source_of(fc.Partition({"store": "store-02"})) is other
    assert sales.source_of(fc.Partition({"store": "store-01"})) is shop


def test_an_unsliced_dataset_reads_through_its_one_source(shop: fc.Source):
    assert fc.Dataset("orders", shop, key="order_id", change=fc.Full()).source_of(None) is shop


def test_a_dataset_read_from_a_table_takes_no_partition(shop: fc.Source, crm: fc.Destination):
    refused(
        "table-with-partition",
        fc.Dataset,
        "sales",
        stores(shop, crm),
        key="sale_id",
        change=fc.Full(),
        partition=fc.ByDay("sold_at"),
    )


def test_a_row_without_a_source_is_refused_naming_the_row(shop: fc.Source, crm: fc.Destination):
    error = refused(
        "slice-without-source", fc.Dataset, "sales", stores(shop, crm, source=None), key="k", change=fc.Full()
    )

    assert error.message == "the store store-02 has no source to read through"


def test_two_rows_of_one_name_are_refused():
    refused("slice-named-twice", fc.Slices, "store", [fc.Slice("store-01"), fc.Slice("store-01")])


def test_a_table_without_rows_is_refused():
    refused("table-without-rows", fc.Slices, "store", [])


def test_a_row_name_the_catalog_cannot_take_is_refused():
    refused("bad-name", fc.Slice, "Store 1")


def test_a_field_that_cannot_name_a_slice_is_refused():
    refused("bad-name", fc.Slices, "", [fc.Slice("store-01")])


def test_a_row_whose_schedule_is_not_one_is_refused():
    refused("bad-schedule", fc.Slice, "store-01", schedule="soon")


# -- fan-out -------------------------------------------------------------------------------------------


def test_a_route_over_a_table_becomes_a_route_per_row(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    flow = fc.Flow("prices", orders, to=[fc.Route(stores(shop, crm), name="store-pos")])

    assert [route.name for route in flow.routes] == ["store-pos-store-01", "store-pos-store-02"]
    assert all(route.destination is crm for route in flow.routes)


def test_the_routes_of_a_table_share_its_route_transforms(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    crm.write_mode = "replace_slice"
    fanned = fc.Route(stores(shop, crm), name="store-pos")
    flow = fc.Flow("prices", orders, to=[fanned])

    @fanned.transform
    def clean(change: fc.Change, ctx: fc.Context) -> fc.Change:
        return change

    assert all(route.transforms == [clean] for route in flow.routes)
    assert {route.write_mode for route in flow.routes} == {"replace_slice"}


def test_the_routes_of_a_table_share_its_budget(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    flow = fc.Flow("prices", orders, to=[fc.Route(stores(shop, crm), name="store-pos", budget="pos-api")])

    assert {route.budget for route in flow.routes} == {"pos-api"}


def test_a_route_over_a_table_needs_a_name(shop: fc.Source, crm: fc.Destination):
    refused("fan-out-without-name", fc.Route, stores(shop, crm))


def test_a_route_over_a_table_whose_row_has_no_destination_is_refused(shop: fc.Source, crm: fc.Destination):
    error = refused("slice-without-destination", fc.Route, stores(shop, crm, destination=None), name="store-pos")

    assert error.message == "the store store-02 has no destination to send to"


def test_a_fanned_out_name_the_catalog_cannot_take_is_refused(shop: fc.Source, crm: fc.Destination):
    refused("bad-name", fc.Route, stores(shop, crm), name="p" * 60)


def test_a_flow_over_a_table_lists_its_rows(shop: fc.Source, crm: fc.Destination):
    sales = fc.Dataset("sales", stores(shop, crm), key="sale_id", change=fc.Full())

    assert fc.Flow("store-sales", sales, to=[crm]).table is sales.source


def test_reading_a_slice_the_table_has_not_is_refused(shop: fc.Source, crm: fc.Destination):
    sales = fc.Dataset("sales", stores(shop, crm), key="sale_id", change=fc.Full())

    refused("no-such-slice", sales.source_of, fc.Partition({"store": "store-09"}))


def test_a_routes_connector_is_its_destination(crm: fc.Destination):
    assert fc.Route(crm).connector is crm


def test_a_dataset_read_from_a_table_is_checked_by_its_first_rows_source(shop: fc.Source, crm: fc.Destination):
    other = copy.copy(shop)
    sales = fc.Dataset("sales", stores(other, crm, source=shop), key="sale_id", change=fc.Full())

    assert sales.first_source is other


def test_a_route_over_the_table_its_flows_dataset_is_read_from_is_refused(shop: fc.Source, crm: fc.Destination):
    sales = fc.Dataset("sales", stores(shop, crm), key="sale_id", change=fc.Full())
    another = stores(shop, crm)  # the same rows, written out a second time

    error = refused(
        "fan-out-of-a-table-dataset", fc.Flow, "store-sales", sales, to=[fc.Route(another, name="store-pos")]
    )

    assert "every store" in error.message


def keep(change: object, ctx: object) -> object:
    return change


def test_a_transform_on_one_rows_route_is_refused(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    flow = fc.Flow("prices", orders, to=[fc.Route(stores(shop, crm), name="store-pos")])

    error = refused("transform-on-fanned-route", flow.route("store-pos-store-01").transform, keep)

    assert "store-pos" in error.fix


def test_a_table_transform_on_one_rows_route_is_refused(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    flow = fc.Flow("prices", orders, to=[fc.Route(stores(shop, crm), name="store-pos")])

    refused("transform-on-fanned-route", flow.route("store-pos-store-02").transform_table, keep)


def test_a_route_over_a_table_renamed_from_another_is_refused(shop: fc.Source, crm: fc.Destination):
    refused("fan-out-renamed", fc.Route, stores(shop, crm), name="store-pos", renamed_from="pos")


def test_a_route_over_a_table_with_a_parent_is_refused(orders: fc.Dataset, shop: fc.Source, crm: fc.Destination):
    parent = fc.ParentRoute(orders, "crm", "order_id")

    refused("fan-out-with-parent", fc.Route, stores(shop, crm), name="store-pos", parent=parent)


def test_a_route_that_replaces_whole_slices_and_waits_for_a_parent_is_refused(orders: fc.Dataset, crm: fc.Destination):
    crm.write_mode = "replace_slice"

    with pytest.raises(fc.FlowCodeError) as refusal:
        fc.Route(crm, parent=fc.ParentRoute(orders, "dw", "order_id"))

    error = refusal.value
    assert (error.code, error.where) == ("slices-with-parent", "route crm")
    assert error.message == "it replaces whole slices and waits for a parent"
    assert error.fix == (
        "Let its destination update by key (write_mode upsert), or leave out parent: a child left out of a "
        "slice's replacement would be removed from the destination."
    )


@pytest.mark.parametrize("mode", ["upsert", "append"])
def test_a_route_that_does_not_replace_slices_may_wait_for_a_parent(orders: fc.Dataset, crm: fc.Destination, mode: str):
    crm.write_mode = cast(WriteMode, mode)

    assert fc.Route(crm, parent=fc.ParentRoute(orders, "dw", "order_id")).parent is not None
