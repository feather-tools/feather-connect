"""Writing a package version's catalog: the definitions file, with each connector's settings schema (spec: flow-library; design decision 2)."""

import hashlib
import importlib.util
import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import fcon_sdk as fc


def catalog(*flows: fc.Flow, datasets: Sequence[fc.Dataset] = ()) -> dict[str, Any]:
    routes = tuple(route for flow in flows for route in flow.routes)
    every = tuple(dict.fromkeys((*datasets, *(flow.dataset for flow in flows))))
    return fc.catalog_definitions(fc.Declarations(flows, every, routes), package="shop-flows", version="1.0")


def item(written: dict[str, Any], group: str, name: str) -> dict[str, Any]:
    return next(each for each in written[group] if each["name"] == name)


def test_the_catalog_names_everything_in_the_package(
    orders: fc.Dataset, warehouse: fc.Destination, crm: fc.Destination
):
    written = catalog(fc.Flow("orders-sync", orders, to=[warehouse, crm], schedule="*/15 * * * *"))

    assert (written["package"], written["version"]) == ("shop-flows", "1.0")
    assert written["flows"] == [
        {
            "name": "shop-flows.orders-sync",
            "dataset": "shop-flows.orders",
            "routes": ["shop-flows.dw", "shop-flows.crm"],
            "settings": {"schedule": "*/15 * * * *"},
        }
    ]
    assert [each["name"] for each in written["datasets"]] == ["shop-flows.orders"]
    assert [each["name"] for each in written["routes"]] == ["shop-flows.dw", "shop-flows.crm"]


# The SHA-256 of the definitions below as the catalog's file held them before connector packages (#118), spelled as
# the server spells them for its checksum: code that binds no connector package records exactly as before.
_BEFORE_CONNECTOR_PACKAGES = "db451103aa3cb6b4e2c6cbfe7d58b2a81a3158b01c08243f894241af5df6b464"


def test_the_definitions_of_code_that_binds_no_connector_package_are_unchanged(
    orders: fc.Dataset, warehouse: fc.Destination, crm: fc.Destination
):
    written = catalog(fc.Flow("orders-sync", orders, to=[warehouse, crm], schedule="*/15 * * * *"))

    spelled = json.dumps(written, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert hashlib.sha256(spelled.encode()).hexdigest() == _BEFORE_CONNECTOR_PACKAGES


def test_a_dataset_item_holds_what_the_code_decides(orders: fc.Dataset, crm: fc.Destination):
    source = type(orders.source)
    dataset = item(catalog(fc.Flow("orders-sync", orders, to=[crm])), "datasets", "shop-flows.orders")

    assert dataset["source"] == {
        "class": f"{source.__module__}.ShopDatabase",
        "described": {"table": "shop.orders"},
        "settings_schema": None,
        "implements": [],
    }
    assert dataset["key"] == "order_id"
    assert dataset["partition"] == [{"name": "day", "kind": "day", "source": "created_at", "buckets": 0}]
    assert dataset["time_zone"] == "UTC"
    assert dataset["change"] == {"kind": "cursor", "field": "updated_at"}
    assert dataset["settings"] == {}
    assert (dataset["shape"], dataset["event_kind"], dataset["partition_labels"]) == (None, None, None)
    assert "renamed_from" not in dataset


def test_a_cursors_overlap_is_the_codes_look_back(shop: fc.Source, crm: fc.Destination):
    orders = fc.Dataset("orders", shop, key="order_id", change=fc.Cursor("updated_at", overlap=timedelta(hours=1)))

    assert item(catalog(fc.Flow("f", orders, to=[crm])), "datasets", "shop-flows.orders")["settings"] == {
        "look-back": "1h"
    }


def test_a_route_item_holds_the_deletes_its_destination_was_given(orders: fc.Dataset, crm: fc.Destination):
    crm.deletes = "soft"

    route = item(catalog(fc.Flow("orders-sync", orders, to=[crm])), "routes", "shop-flows.crm")

    assert route["destination"]["deletes"] == "soft"


def test_a_route_item_holds_its_destination_with_its_settings_schema(orders: fc.Dataset, crm: fc.Destination):
    route = item(catalog(fc.Flow("orders-sync", orders, to=[crm])), "routes", "shop-flows.crm")

    destination = route["destination"]
    assert destination["class"] == f"{type(crm).__module__}.Crm"
    assert destination["repeat_safe"] == "idempotency_key"
    assert (destination["deletes"], destination["key_memory"]) == ("apply", None)
    properties = destination["settings_schema"]["properties"]
    assert properties["batch_size"] == {"type": "integer", "default": 500}
    assert properties["token"] == {"type": "string", "writeOnly": True, "x-fcon-secret": "crm_token"}
    assert (route["flow"], route["dataset"], route["write_mode"]) == (
        "shop-flows.orders-sync",
        "shop-flows.orders",
        "upsert",
    )
    assert (route["parent"], route["priority"], route["dedupe_key"], route["transforms"]) == (None, None, None, [])
    assert "renamed_from" not in route


def test_a_route_item_names_the_budget_it_writes_through(orders: fc.Dataset, crm: fc.Destination):
    route = item(
        catalog(fc.Flow("orders-sync", orders, to=[fc.Route(crm, budget="crm-api")])), "routes", "shop-flows.crm"
    )

    assert route["budget"] == "crm-api"


def test_a_route_item_says_what_its_changes_are_shown_by(orders: fc.Dataset, crm: fc.Destination):
    route = fc.Route(crm, review=fc.Review(title="name", fields=("price",)))

    kept = item(catalog(fc.Flow("orders-sync", orders, to=[route])), "routes", "shop-flows.crm")

    assert kept["review"] == {"title": "name", "fields": ["price"]}


def test_a_route_without_a_review_writes_none_so_its_definitions_are_unchanged(orders: fc.Dataset, crm: fc.Destination):
    kept = item(catalog(fc.Flow("orders-sync", orders, to=[fc.Route(crm)])), "routes", "shop-flows.crm")

    assert "review" not in kept


def test_a_route_without_a_budget_writes_none_so_its_definitions_are_unchanged(orders: fc.Dataset, crm: fc.Destination):
    route = item(catalog(fc.Flow("orders-sync", orders, to=[crm])), "routes", "shop-flows.crm")

    assert "budget" not in route


def whole_totals(table: object, ctx: fc.Context) -> object:
    return table


def test_a_route_item_names_its_table_transforms(orders: fc.Dataset, crm: fc.Destination):
    flow = fc.Flow("orders-sync", orders, to=[crm])
    flow.route("crm").transform_table(whole_totals)

    route = item(catalog(flow), "routes", "shop-flows.crm")

    assert route["table_transforms"] == [f"{__name__}.whole_totals"]


def is_new(change: fc.Change) -> bool:
    """A precondition of a route."""
    return change.maybe_sent


def test_a_route_item_holds_what_its_flow_says_about_approval(orders: fc.Dataset, crm: fc.Destination):
    rules = {"no-free-items": fc.Rule("price < 1.00", required=True)}
    route = fc.Route(crm, approval=fc.Approval(mode="watch", rules=rules))
    route.needs_approval(is_new)

    written = item(catalog(fc.Flow("orders-sync", orders, to=[route])), "routes", "shop-flows.crm")

    assert written["settings"] == {
        "approval": "watch",
        "approval-rule.no-free-items": "price < 1.00",
        "approval-rule.is-new": "flow code",
    }
    assert written["approval_required"] == {"rules": ["no-free-items"], "mass_delete": False}


def test_a_route_that_says_nothing_about_approval_leaves_its_definition_as_it_was(
    orders: fc.Dataset, crm: fc.Destination
):
    written = item(catalog(fc.Flow("orders-sync", orders, to=[crm])), "routes", "shop-flows.crm")

    assert "settings" not in written
    assert "approval_required" not in written


class Remembering(fc.Destination):
    """A destination that remembers an idempotency key for a day."""

    repeat_safe = "idempotency_key"
    key_memory = timedelta(days=1)

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied")


def label_shop(values: Mapping[str, object]) -> dict[str, str]:
    """A slice's labels from its values."""
    return {"shop": f"Shop {values.get('shop')}"}


def to_api(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """A route transform that changes nothing."""
    return change


def test_renames_parents_transforms_and_a_key_memory_are_written(shop: fc.Source, warehouse: fc.Destination):
    orders = fc.Dataset("sales", shop, key="order_id", change=fc.Full(), renamed_from="orders", shape={"order_id": int})
    lines = fc.Dataset("lines", shop, key="line_id", change=fc.Full(), partition_labels=label_shop)
    parent = fc.ParentRoute(orders, "dw", "order_id")
    child = fc.Route(Remembering("api"), name="lines-api", parent=parent, priority=2, renamed_from="lines-crm")
    child.transform(to_api)

    written = catalog(fc.Flow("sales-sync", orders, to=[warehouse]), fc.Flow("lines-sync", lines, to=[child]))

    sales = item(written, "datasets", "shop-flows.sales")
    assert sales["renamed_from"] == "shop-flows.orders"
    assert sales["shape"] == {"order_id": {"kind": "integer", "optional": False}}
    assert item(written, "datasets", "shop-flows.lines")["partition_labels"] == f"{label_shop.__module__}.label_shop"
    route = item(written, "routes", "shop-flows.lines-api")
    assert route["renamed_from"] == "shop-flows.lines-crm"
    assert route["parent"] == {"dataset": "shop-flows.sales", "route": "shop-flows.dw", "link_field": "order_id"}
    assert route["priority"] == 2
    assert route["destination"]["key_memory"] == "1d"
    assert route["transforms"] == [f"{to_api.__module__}.to_api"]


def test_a_pushed_dataset_says_whether_its_events_are_full_or_trigger(
    shop: fc.Source, shop_api: fc.Source, crm: fc.Destination
):
    full = fc.Dataset("order-events", shop, key="order_id", change=fc.Events())
    trigger = fc.Dataset("order-pings", shop_api, key="order_id", change=fc.Events())

    written = catalog(fc.Flow("f", full, to=[crm]), datasets=[trigger])

    assert item(written, "datasets", "shop-flows.order-events")["event_kind"] == "full"
    assert item(written, "datasets", "shop-flows.order-pings")["event_kind"] == "trigger"
    assert item(written, "datasets", "shop-flows.order-pings")["source"]["implements"] == ["fetch"]


def test_a_flow_without_a_schedule_gives_no_settings(orders: fc.Dataset, crm: fc.Destination):
    assert catalog(fc.Flow("f", orders, to=[crm]))["flows"][0]["settings"] == {}


def test_a_package_name_the_catalog_cannot_take_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.catalog_definitions(fc.Declarations((), (), ()), package="Shop Flows", version="1.0")

    assert caught.value.code == "bad-package-name"


def test_the_catalog_file_is_the_definitions_as_utf8_json(tmp_path: Path, orders: fc.Dataset, crm: fc.Destination):
    flow = fc.Flow("orders-sync", orders, to=[crm])
    declared = fc.Declarations((flow,), (orders,), flow.routes)
    path = tmp_path / "shop-flows-1.0.json"

    fc.write_catalog(path, declared, package="shop-flows", version="1.0")

    expected = fc.catalog_definitions(declared, package="shop-flows", version="1.0")
    assert json.loads(path.read_text(encoding="utf-8")) == expected


class Reversing(fc.Destination):
    """A destination that can undo a block it wrote."""

    repeat_safe = "idempotency_key"

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)

    def reverse(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)


def test_a_destination_item_says_whether_it_can_reverse(orders: fc.Dataset, crm: fc.Destination):
    flow = fc.Flow("orders-sync", orders, to=[crm, fc.Route(Reversing("dw"), name="dw")])

    assert item(catalog(flow), "routes", "shop-flows.crm")["destination"]["can_reverse"] is False
    assert item(catalog(flow), "routes", "shop-flows.dw")["destination"]["can_reverse"] is True


# A dataset transform written three ways: as first built, with only comments and layout changed, doing something else.
_CLEAN = '''
def clean(change, ctx):
    """Each name without the spaces around it."""
    return change.record["name"].strip()
'''
_CLEAN_RELAID = '''
def clean(change, ctx):
    """Each name without the spaces around it."""
    # the spaces are the source's, never meant
    return change.record[ "name" ].strip(  )
'''
_CLEAN_CHANGED = '''
def clean(change, ctx):
    """Each name without the spaces around it."""
    return change.record["name"].strip().title()
'''


def fingerprints(tmp_path: Path, shop: fc.Source, crm: fc.Destination, text: str) -> Any:
    """The catalog's transform fingerprints of a dataset whose transform is the function `clean` in `text`."""
    module = tmp_path / "shop_transforms.py"
    module.write_text(text, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("shop_transforms", module)
    assert spec is not None and spec.loader is not None
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    orders = fc.Dataset("orders", shop, key="order_id", change=fc.Full())
    orders.transform(loaded.clean)
    return item(catalog(fc.Flow("f", orders, to=[crm])), "datasets", "shop-flows.orders")["transform_fingerprints"]


def test_a_dataset_transform_has_a_fingerprint_of_its_code(tmp_path: Path, shop: fc.Source, crm: fc.Destination):
    written = fingerprints(tmp_path, shop, crm, _CLEAN)

    assert list(written) == ["shop_transforms.clean"]
    assert (
        written["shop_transforms.clean"] != fingerprints(tmp_path, shop, crm, _CLEAN_CHANGED)["shop_transforms.clean"]
    )


def test_comments_and_layout_leave_the_fingerprint_alone(tmp_path: Path, shop: fc.Source, crm: fc.Destination):
    assert fingerprints(tmp_path, shop, crm, _CLEAN) == fingerprints(tmp_path, shop, crm, _CLEAN_RELAID)


def test_a_transform_whose_code_cannot_be_read_has_no_fingerprint(shop: fc.Source, crm: fc.Destination):
    orders = fc.Dataset("orders", shop, key="order_id", change=fc.Full())
    orders.transform(print)  # a builtin: no Python source to read

    assert (
        item(catalog(fc.Flow("f", orders, to=[crm])), "datasets", "shop-flows.orders")["transform_fingerprints"] == {}
    )


# -- slice tables (issue 94, design decisions 1 and 5) -----------------------------------------------


def test_a_dataset_read_from_a_table_lists_its_rows_with_their_sources(
    shop: fc.Source, shop_api: fc.Source, crm: fc.Destination
):
    table = fc.Slices("store", [fc.Slice("store-01", source=shop), fc.Slice("store-02", source=shop_api)])
    sales = fc.Dataset("sales", table, key="sale_id", change=fc.Full())

    dataset = item(catalog(fc.Flow("store-sales", sales, to=[crm])), "datasets", "shop-flows.sales")

    assert dataset["source"] is None
    assert dataset["slices"]["field"] == "store"
    assert [(row["name"], row["source"]["implements"]) for row in dataset["slices"]["rows"]] == [
        ("store-01", []),
        ("store-02", ["fetch"]),
    ]


def test_a_dataset_read_from_a_table_says_its_host_fetches_through_a_rows_source(shop: fc.Source, crm: fc.Destination):
    """Newest-version-wins, design decision 7: a package built with an earlier library says nothing, so fetches none."""
    sales = fc.Dataset(
        "sales", fc.Slices("store", [fc.Slice("store-01", source=shop)]), key="sale_id", change=fc.Full()
    )

    dataset = item(catalog(fc.Flow("store-sales", sales, to=[crm])), "datasets", "shop-flows.sales")

    assert dataset["slices"]["fetches_by_row"] is True


def test_a_flow_over_a_table_lists_its_rows_with_their_schedules(shop: fc.Source, crm: fc.Destination):
    table = fc.Slices(
        "store", [fc.Slice("store-01", source=shop, schedule="5 * * * *"), fc.Slice("store-02", source=shop)]
    )
    sales = fc.Dataset("sales", table, key="sale_id", change=fc.Full())

    flow = item(
        catalog(fc.Flow("store-sales", sales, to=[crm], schedule="0 * * * *")), "flows", "shop-flows.store-sales"
    )

    assert flow["slices"] == [
        {"values": {"store": "store-01"}, "schedule": "5 * * * *"},
        {"values": {"store": "store-02"}, "schedule": None},
    ]


class PricesApi(fc.Source):
    """A source that reads through a connection it names."""

    connection = "erp-prices"


def prices(connection: str | None = "erp-prices") -> fc.Dataset:
    source = PricesApi()
    source.connection = connection
    return fc.Dataset("prices", source, key="sku", change=fc.Full())


def test_a_connectors_connection_is_written_in_its_item(crm: fc.Destination):
    written = catalog(fc.Flow("prices-sync", prices(), to=[crm]))

    assert item(written, "datasets", "shop-flows.prices")["source"]["connection"] == "erp-prices"


def test_a_connector_without_a_connection_writes_none_so_its_definitions_are_unchanged(crm: fc.Destination):
    written = catalog(fc.Flow("prices-sync", prices(None), to=[crm]))

    assert "connection" not in item(written, "datasets", "shop-flows.prices")["source"]
    assert "connection" not in item(written, "routes", "shop-flows.crm")["destination"]


@pytest.mark.parametrize("connection", ["ERP prices", "", "-erp", "e" * 65, "erp_prices"])
def test_a_connection_name_the_catalog_cannot_take_is_refused(crm: fc.Destination, connection: str):
    with pytest.raises(fc.FlowCodeError) as caught:
        catalog(fc.Flow("prices-sync", prices(connection), to=[crm]))

    assert caught.value.code == "bad-connection-name"


def test_a_webhook_secret_on_a_source_with_no_connection_is_refused(crm: fc.Destination):
    events = fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256")
    source = PricesApi()
    source.connection = None
    dataset = fc.Dataset("orders", source, key="order_id", change=events)

    with pytest.raises(fc.FlowCodeError) as caught:
        catalog(fc.Flow("orders-sync", dataset, to=[crm]))

    assert caught.value.code == "webhook-without-connection"


def test_a_webhook_secret_on_a_source_with_a_connection_is_written(crm: fc.Destination):
    events = fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256")
    written = catalog(
        fc.Flow("orders-sync", fc.Dataset("orders", PricesApi(), key="order_id", change=events), to=[crm])
    )

    assert item(written, "datasets", "shop-flows.orders")["change"]["secret"] == "shop_webhook"


def test_two_datasets_sharing_a_connections_webhook_secret_are_refused(crm: fc.Destination):
    events = fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256")
    orders = fc.Dataset("orders", PricesApi(), key="order_id", change=events)
    refunds = fc.Dataset("refunds", PricesApi(), key="refund_id", change=events)

    with pytest.raises(fc.FlowCodeError) as caught:
        catalog(fc.Flow("orders-sync", orders, to=[crm]), datasets=[refunds])

    assert caught.value.code == "shared-webhook-secret"


class KeepsMissing(fc.Source):
    """A source that says a record missing from a read is kept, not deleted."""

    deletes_note = fc.CheckNote("missing-records-kept", "a record missing is kept", "Give one=.")


@pytest.mark.parametrize(
    "source",
    [
        KeepsMissing(),
        fc.Slices("shop", [fc.Slice("north", source=fc.Source()), fc.Slice("south", source=KeepsMissing())]),
    ],
    ids=["its-source", "a-row-of-its-table"],
)
def test_a_full_read_of_a_source_that_keeps_missing_records_is_written(source: fc.Source | fc.Slices):
    """A full read deletes a missing record only once the source says it is not there (#206): nothing to refuse."""
    orders = fc.Dataset("orders", source, key="order_id", change=fc.Full())

    assert item(catalog(datasets=[orders]), "datasets", "shop-flows.orders")["change"]["kind"] == "full"


def test_a_read_by_change_of_a_source_that_keeps_missing_records_is_written():
    orders = fc.Dataset("orders", KeepsMissing(), key="order_id", change=fc.Cursor("updated_at"))

    assert item(catalog(datasets=[orders]), "datasets", "shop-flows.orders")["change"]["kind"] == "cursor"


class OneAtATime(fc.Destination):
    """A destination that makes a call for each record."""

    repeat_safe = "update_by_key"
    records_per_block = 1

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied")


def test_a_destinations_own_batch_size_is_the_codes_setting_of_its_route(orders: fc.Dataset):
    route = fc.Route(OneAtATime("shop"), approval="every-record")

    settings = item(catalog(fc.Flow("f", orders, to=[route])), "routes", "shop-flows.shop")["settings"]

    assert settings == {"batch-size": "1"} | route.approval_settings


# -- several triggers on one polled dataset (issue 207, design decision 1) ---------------------------

SIGNED = fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha256")


def polled(source: fc.Source, name: str = "orders", **triggers: Any) -> fc.Dataset:
    return fc.Dataset(name, source, key="order_id", change=fc.Cursor("updated_at"), **triggers)


def test_a_polled_datasets_webhooks_and_comparison_are_kept_beside_its_change(shop_api: fc.Source):
    orders = polled(shop_api, pushes=fc.Events(), compare=fc.Compare("every 1440m"))

    dataset = item(catalog(datasets=[orders]), "datasets", "shop-flows.orders")

    assert (dataset["pushes"], dataset["compare"]) == (fc.Events().as_json(), {"schedule": "every 1440m"})


def test_a_polled_dataset_without_other_triggers_writes_none_of_them(shop_api: fc.Source):
    dataset = item(catalog(datasets=[polled(shop_api)]), "datasets", "shop-flows.orders")

    assert ("pushes" in dataset, "compare" in dataset) == (False, False)


def test_a_comparisons_schedule_is_the_codes_full_comparison_schedule(shop_api: fc.Source):
    orders = polled(shop_api, compare=fc.Compare("0 2 * * *"))

    assert item(catalog(datasets=[orders]), "datasets", "shop-flows.orders")["settings"] == {
        "full-comparison-schedule": "0 2 * * *"
    }


@pytest.mark.parametrize("trigger", [{"pushes": fc.Events()}, {"compare": fc.Compare("0 2 * * *")}])
def test_a_polled_dataset_with_another_trigger_over_a_source_that_fetches_takes_events_by_key(
    shop_api: fc.Source, trigger: dict[str, Any]
):
    assert item(catalog(datasets=[polled(shop_api, **trigger)]), "datasets", "shop-flows.orders")["event_kind"] == (
        "trigger"
    )


def test_a_polled_dataset_with_another_trigger_over_a_source_that_cannot_fetch_takes_no_events(shop: fc.Source):
    orders = polled(shop, compare=fc.Compare("0 2 * * *"))

    assert item(catalog(datasets=[orders]), "datasets", "shop-flows.orders")["event_kind"] is None


def test_a_webhook_secret_given_as_pushes_on_a_source_with_no_connection_is_refused():
    source = PricesApi()
    source.connection = None

    with pytest.raises(fc.FlowCodeError) as caught:
        catalog(datasets=[polled(source, pushes=SIGNED)])

    assert caught.value.code == "webhook-without-connection"


def test_a_pushed_and_a_polled_dataset_sharing_a_webhook_secret_are_refused():
    refunds = fc.Dataset("refunds", PricesApi(), key="refund_id", change=SIGNED)

    with pytest.raises(fc.FlowCodeError) as caught:
        catalog(datasets=[polled(PricesApi(), pushes=SIGNED), refunds])

    assert caught.value.code == "shared-webhook-secret"
