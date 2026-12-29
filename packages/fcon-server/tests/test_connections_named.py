"""The connections the code names (connection-secrets decisions 1 and 2).

A dataset's source and a route's destination may name a connection; a connection's settings and
secrets are the union of those connectors' settings schemas, the first entry by name winning
when two describe the same field.
"""

from typing import Any

import pytest
from connections_kit import CODE_BASE_ADDRESS, ErpSettings, ErpWriteSettings

from fcon_server.connections.named import (
    NamedConnection,
    Use,
    as_text,
    connection_of,
    connector_of,
    merged,
    of_slice,
    side_of,
    uses,
)


def dataset(connection: str | None, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    source: dict[str, Any] = {"class": "shop.Erp", "described": {}, "settings_schema": schema}
    return {"source": source | ({} if connection is None else {"connection": connection})}


def route(connection: str | None, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    destination: dict[str, Any] = {"class": "shop.ErpWrite", "described": {}, "settings_schema": schema}
    return {
        "dataset": "shop.prices",
        "destination": destination | ({} if connection is None else {"connection": connection}),
    }


def stores(*connections: str) -> dict[str, Any]:
    """A dataset read from a table of stores (#94), store-01, store-02... each through its own connection."""
    rows = [
        {"name": f"store-{n:02}", "source": dataset(connection)["source"]}
        for n, connection in enumerate(connections, start=1)
    ]
    return {"source": None, "slices": {"field": "store", "rows": rows}}


def test_a_dataset_read_from_a_table_names_no_connection_of_its_own():
    assert connection_of(stores("store-01")) is None


def test_a_stores_slice_takes_its_rows_source_and_so_its_connection():
    assert connection_of(of_slice(stores("store-01", "store-02"), {"store": "store-02"})) == "store-02"


@pytest.mark.parametrize("values", [None, {"store": "store-09"}])
def test_without_a_row_of_the_slice_the_definition_is_as_it_is(values: dict[str, str] | None):
    assert of_slice(stores("store-01"), values) == stores("store-01")


def test_an_entry_without_a_table_is_one_use_of_its_connector():
    assert uses("shop.prices", dataset("erp-prices")) == [Use("shop.prices", dataset("erp-prices"))]


def test_a_dataset_read_from_a_table_is_one_use_per_row():
    found = uses("shop.sales", stores("store-01", "store-02"))

    assert [(use.user, connection_of(use.definition), use.slice) for use in found] == [
        ("shop.sales (store-01)", "store-01", {"store": "store-01"}),
        ("shop.sales (store-02)", "store-02", {"store": "store-02"}),
    ]


def test_a_datasets_connector_is_its_source():
    assert connector_of(dataset("erp-prices")) == dataset("erp-prices")["source"]


def test_a_routes_connector_is_its_destination():
    assert connector_of(route("erp-prices")) == route("erp-prices")["destination"]


def test_a_flow_has_no_connector():
    assert connector_of({"name": "shop.daily"}) is None


def test_a_datasets_connection_is_its_sources():
    assert connection_of(dataset("erp-prices")) == "erp-prices"


def test_a_routes_connection_is_its_destinations():
    assert connection_of(route("erp-orders")) == "erp-orders"


def test_a_connector_that_names_none_has_no_connection():
    assert connection_of(dataset(None)) is None


def test_a_flow_has_no_connection():
    assert connection_of({"name": "shop.daily"}) is None


def test_a_connections_plain_fields_and_secrets_come_from_its_schema():
    found = merged([("shop.prices", dataset("erp-prices", ErpSettings.schema()))])

    assert found == {
        "erp-prices": NamedConnection(
            name="erp-prices",
            users=("shop.prices",),
            settings={
                "base_address": ErpSettings.schema()["properties"]["base_address"],
                "client_id": ErpSettings.schema()["properties"]["client_id"],
                "batch_size": ErpSettings.schema()["properties"]["batch_size"],
            },
            secrets={"erp-api-key": "api_key"},
        )
    }


def test_a_datasets_webhook_secret_is_a_secret_of_its_sources_connection():
    orders = dataset("shop-orders") | {
        "change": {"kind": "events", "secret": "shop_webhook", "signature": "hmac-sha256"}
    }

    assert merged([("shop.orders", orders)])["shop-orders"].secrets == {"shop_webhook": "shop_webhook"}


def test_a_polled_datasets_webhook_secret_from_its_pushes_is_a_secret_of_its_sources_connection():
    orders = dataset("shop-orders") | {
        "change": {"kind": "cursor", "field": "updated_at"},
        "pushes": {"kind": "events", "secret": "shop_webhook", "signature": "hmac-sha256"},
    }

    assert merged([("shop.orders", orders)])["shop-orders"].secrets == {"shop_webhook": "shop_webhook"}


def test_a_dataset_pushed_without_a_webhook_secret_adds_no_secret():
    orders = dataset("shop-orders") | {"change": {"kind": "events", "secret": None, "signature": None}}

    assert merged([("shop.orders", orders)])["shop-orders"].secrets == {}


def test_entries_naming_no_connection_are_left_out():
    assert merged([("shop.prices", dataset(None, ErpSettings.schema()))]) == {}


def test_a_connector_without_settings_names_a_connection_with_no_fields():
    found = merged([("shop.prices", dataset("erp-prices"))])

    assert found["erp-prices"] == NamedConnection("erp-prices", ("shop.prices",), {}, {})


def test_the_fields_of_every_connector_naming_the_connection_are_merged():
    found = merged(
        [
            ("shop.prices", dataset("erp-prices", ErpSettings.schema())),
            ("shop.prices-to-erp", route("erp-prices", ErpWriteSettings.schema())),
        ]
    )

    assert set(found["erp-prices"].settings) == {"base_address", "client_id", "batch_size", "timeout_s"}
    assert set(found["erp-prices"].secrets) == {"erp-api-key", "erp-write-key"}


def test_every_entry_naming_the_connection_uses_it_in_name_order():
    found = merged(
        [
            ("shop.prices-to-erp", route("erp-prices", ErpWriteSettings.schema())),
            ("shop.prices", dataset("erp-prices", ErpSettings.schema())),
        ]
    )

    assert found["erp-prices"].users == ("shop.prices", "shop.prices-to-erp")


def test_the_first_entry_by_name_wins_a_field_two_describe():
    found = merged(
        [
            ("shop.prices-to-erp", route("erp-prices", ErpWriteSettings.schema())),
            ("shop.prices", dataset("erp-prices", ErpSettings.schema())),
        ]
    )

    assert found["erp-prices"].settings["base_address"]["default"] == CODE_BASE_ADDRESS


def test_connections_of_other_names_are_kept_apart():
    found = merged(
        [
            ("shop.prices", dataset("erp-prices", ErpSettings.schema())),
            ("shop.prices-to-erp", route("erp-orders", ErpWriteSettings.schema())),
        ]
    )

    assert set(found["erp-orders"].settings) == {"base_address", "timeout_s"}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("https://erp.example.test", "https://erp.example.test"),
        (500, "500"),
        (1.5, "1.5"),
        (True, "true"),
        (False, "false"),
        (None, "none"),
    ],
)
def test_a_value_is_spelled_as_the_environments_text(value: object, text: str):
    assert as_text(value) == text


def sided(definition: dict[str, Any], side: str) -> dict[str, Any]:
    """The definition, its connector bound from a connector package's stream or operation on `side` (ADR 0041)."""
    kind = "source" if "source" in definition else "destination"
    return {**definition, kind: {**definition[kind], "side": side}}


def test_a_connector_of_a_package_names_each_setting_on_both_sides():
    found = merged([("shop.invoices", sided(dataset("shop-till", ErpSettings.schema()), "read"))])

    assert set(found["shop-till"].settings) == {
        f"{side}.{name}" for side in ("read", "write") for name in ("base_address", "client_id", "batch_size")
    }


def test_a_connector_of_a_package_names_each_secret_on_both_sides():
    found = merged([("shop.invoices", sided(dataset("shop-till", ErpSettings.schema()), "read"))])

    assert found["shop-till"].secrets == {"read.erp-api-key": "read.api_key", "write.erp-api-key": "write.api_key"}


def test_a_side_keeps_its_settings_schema():
    found = merged([("shop.prices", sided(route("shop-till", ErpWriteSettings.schema()), "write"))])

    assert found["shop-till"].settings["write.timeout_s"] == ErpWriteSettings.schema()["properties"]["timeout_s"]


def test_a_connector_with_no_known_side_keeps_its_names():
    found = merged([("shop.prices", sided(dataset("erp-prices", ErpSettings.schema()), "both"))])

    assert set(found["erp-prices"].secrets) == {"erp-api-key"}


@pytest.mark.parametrize(("side", "found"), [("read", "read"), ("write", "write"), ("both", None), (None, None)])
def test_a_connectors_side_is_read_or_write(side: str | None, found: str | None):
    connector = dataset("shop-till")["source"] | ({} if side is None else {"side": side})

    assert side_of(connector) == found


def signing_in(definition: dict[str, Any], side: str) -> dict[str, Any]:
    """The entry's connector bound from a package on `side`, whose connection signs in (a sign_in, as names)."""
    sided_definition = sided(definition, side)
    kind = "source" if "source" in sided_definition else "destination"
    return {**sided_definition, kind: {**sided_definition[kind], "sign_in": {"grant": "client_credentials"}}}


def test_a_connection_a_package_signs_in_to_keeps_the_first_connector_by_name_that_does():
    first = signing_in(dataset("shop-till", ErpSettings.schema()), "read")
    found = merged(
        [("shop.prices", signing_in(route("shop-till", ErpWriteSettings.schema()), "write")), ("shop.invoices", first)]
    )

    assert found["shop-till"].sign_in == first["source"]


def test_a_connection_no_connector_signs_in_to_keeps_none():
    found = merged([("shop.invoices", sided(dataset("shop-till", ErpSettings.schema()), "read"))])

    assert found["shop-till"].sign_in is None
