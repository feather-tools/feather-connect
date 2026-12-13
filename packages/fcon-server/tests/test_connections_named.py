"""The connections the code names (connection-secrets decisions 1 and 2).

A dataset's source and a route's destination may name a connection; a connection's settings and
secrets are the union of those connectors' settings schemas, the first entry by name winning
when two describe the same field.
"""

from typing import Any

import pytest

from fcon_sdk.settings import Secret, Settings
from fcon_server.connections.named import NamedConnection, as_text, connection_of, connector_of, merged


class ErpSettings(Settings):
    """The ERP's settings as a source names them."""

    base_address: str = "https://erp.example.test/api"
    client_id: str
    api_key: Secret = Secret("erp-api-key")


class ErpWriteSettings(Settings):
    """The ERP's settings as a destination names them: one field shared, one of its own."""

    base_address: str = "https://other.example.test/api"
    timeout_s: int = 30
    write_key: Secret = Secret("erp-write-key")


def dataset(connection: str | None, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    source: dict[str, Any] = {"class": "shop.Erp", "described": {}, "settings_schema": schema}
    return {"source": source | ({} if connection is None else {"connection": connection})}


def route(connection: str | None, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    destination: dict[str, Any] = {"class": "shop.ErpWrite", "described": {}, "settings_schema": schema}
    return {
        "dataset": "shop.prices",
        "destination": destination | ({} if connection is None else {"connection": connection}),
    }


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
            },
            secrets={"erp-api-key": "api_key"},
        )
    }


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

    assert set(found["erp-prices"].settings) == {"base_address", "client_id", "timeout_s"}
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

    assert found["erp-prices"].settings["base_address"]["default"] == "https://erp.example.test/api"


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
