"""The catalog of code that binds connector packages (spec: connector-packages; design decisions 4 and 6).

Each bound connector's item records its binding and the connection's side it uses; the top-level
`connector_packages` lists each package used, with its version, capabilities, streams and
operations.
"""

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage, OAuth2, Stream

from .conftest import TILL, Invoices, TillConnection, install

pytestmark = pytest.mark.usefixtures("installed")


def catalog(*flows: fc.Flow, datasets: Sequence[fc.Dataset] = ()) -> dict[str, Any]:
    routes = tuple(route for flow in flows for route in flow.routes)
    every = tuple(dict.fromkeys((*datasets, *(flow.dataset for flow in flows))))
    return fc.catalog_definitions(fc.Declarations(flows, every, routes), package="shop-flows", version="1.0")


def item(written: dict[str, Any], group: str, name: str) -> dict[str, Any]:
    return next(each for each in written[group] if each["name"] == name)


def prices_sync(till: ConnectorPackage, source: fc.Source | None = None) -> fc.Flow:
    invoices = fc.Dataset("invoices", source or till.stream("invoices", connection="shop-till"))
    return fc.Flow("prices-sync", invoices, to=[till.operation("prices", connection="shop-till")])


def test_a_dataset_reading_a_stream_records_its_binding(till: ConnectorPackage):
    source = item(catalog(prices_sync(till)), "datasets", "shop-flows.invoices")["source"]

    assert source["binding"] == {
        "package": TILL,
        "version": "1.2",
        "stream": "invoices",
        "own": False,
        "based_on": None,
    }


def test_a_stream_reads_through_the_read_side_of_its_connection(till: ConnectorPackage):
    source = item(catalog(prices_sync(till)), "datasets", "shop-flows.invoices")["source"]

    assert (source["connection"], source["side"]) == ("shop-till", "read")
    assert source["settings_schema"] == TillConnection.schema()


def test_a_route_writing_through_an_operation_records_its_binding_on_the_write_side(till: ConnectorPackage):
    destination = item(catalog(prices_sync(till)), "routes", "shop-flows.prices")["destination"]

    assert destination["binding"] == {
        "package": TILL,
        "version": "1.2",
        "operation": "prices",
        "own": False,
        "based_on": None,
    }
    assert destination["side"] == "write"


def test_the_flows_own_stream_built_on_the_packages_is_recorded_as_its_own(till: ConnectorPackage):
    own = till.own_stream(Stream("invoices", Invoices, based_on="invoices"), connection="shop-till")

    source = item(catalog(prices_sync(till, own)), "datasets", "shop-flows.invoices")["source"]

    assert (source["binding"]["own"], source["binding"]["based_on"]) == (True, "invoices")


def test_the_catalog_lists_each_connector_package_used_once(till: ConnectorPackage):
    written = catalog(prices_sync(till))

    assert [(each["name"], each["version"], each["display_name"]) for each in written["connector_packages"]] == [
        (TILL, "1.2", "Connector for Till")
    ]


def test_a_listed_package_says_what_it_can_do(till: ConnectorPackage):
    listed = catalog(prices_sync(till))["connector_packages"][0]

    assert listed["capabilities"] == {
        "read_modes": ["cursor"],
        "repeat_safe": "update_by_key",
        "deletes": "skip",
        "calls_per_minute": 100,
        "calls_per_day": None,
    }


def test_a_listed_package_lists_its_streams_and_operations(till: ConnectorPackage):
    listed = catalog(prices_sync(till))["connector_packages"][0]

    assert listed["streams"] == [
        {
            "name": "invoices",
            "key": "invoice_id",
            "change": {"kind": "cursor", "field": "updated_at"},
            "shape": {
                "invoice_id": {"kind": "text", "optional": False},
                "total": {"kind": "number", "optional": False},
            },
            "overridable": ["lookback"],
        }
    ]
    assert listed["operations"] == [
        {
            "name": "prices",
            "key": "sku",
            "shape": None,
            "write_mode": "upsert",
            "repeat_safe": "update_by_key",
            "deletes": "apply",
            "overridable": ["pricebook"],
        }
    ]


class Members(fc.Source):
    """A loyalty system's members."""


def test_each_package_used_is_listed_in_the_order_the_code_first_uses_it(
    till: ConnectorPackage, installed: Path, crm: fc.Destination
):
    install(installed, "shop-loyalty", "0.4")
    loyalty = ConnectorPackage(
        "shop-loyalty",
        system="Loyalty",
        connection=TillConnection,
        streams=[Stream("members", Members, key="member_id", change=fc.Full())],
    )
    members = fc.Dataset("members", loyalty.stream("members", connection="shop-loyalty"))

    written = catalog(prices_sync(till), fc.Flow("members-sync", members, to=[crm]))

    assert [(each["name"], each["version"]) for each in written["connector_packages"]] == [
        (TILL, "1.2"),
        ("shop-loyalty", "0.4"),
    ]


def test_a_table_whose_rows_read_a_stream_lists_its_package(till: ConnectorPackage, crm: fc.Destination):
    stores = fc.Slices("store", [fc.Slice("store-01", source=till.stream("invoices", connection="till-01"))])
    invoices = fc.Dataset("invoices", stores, key="invoice_id", change=fc.Cursor("updated_at"))

    written = catalog(fc.Flow("store-invoices", invoices, to=[crm]))

    assert [each["name"] for each in written["connector_packages"]] == [TILL]
    assert item(written, "datasets", "shop-flows.invoices")["slices"]["rows"][0]["source"]["side"] == "read"


def test_code_that_binds_no_package_has_no_connector_packages(orders: fc.Dataset, crm: fc.Destination):
    written = catalog(fc.Flow("orders-sync", orders, to=[crm]))

    assert "connector_packages" not in written
    assert "binding" not in item(written, "datasets", "shop-flows.orders")["source"]
    assert "side" not in item(written, "routes", "shop-flows.crm")["destination"]


class SignedInTill(fc.Settings):
    """A till side that signs in with OAuth2: its addresses, its client details."""

    base_url: str = "https://till.example.test/api"
    token_url: str = "https://till.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    page_size: int = 100


def signed_in_till(till: ConnectorPackage) -> ConnectorPackage:
    sign_in = OAuth2(
        grant="client_credentials",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        base_url="base_url",
    )
    return replace(till, connection=SignedInTill, sign_in=sign_in)


def test_a_connector_of_a_package_that_signs_in_carries_the_sign_in_as_names(till: ConnectorPackage):
    source = item(catalog(prices_sync(signed_in_till(till))), "datasets", "shop-flows.invoices")["source"]

    assert source["sign_in"] == {
        "grant": "client_credentials",
        "token_url": "token_url",
        "client_id": "client_id",
        "client_secret": "client_secret",
        "refresh_token": None,
        "scope": None,
        "client_auth": "basic",
        "auth_scheme": "Bearer",
        "base_url": "base_url",
    }


def test_a_connector_of_a_package_that_signs_in_marks_its_sign_in_fields(till: ConnectorPackage):
    destination = item(catalog(prices_sync(signed_in_till(till))), "routes", "shop-flows.prices")["destination"]

    marked = [
        name for name, schema in destination["settings_schema"]["properties"].items() if "x-fcon-sign-in" in schema
    ]
    assert marked == ["base_url", "token_url", "client_id", "client_secret"]


def test_a_connector_of_a_package_that_does_not_sign_in_carries_no_sign_in(till: ConnectorPackage):
    source = item(catalog(prices_sync(till)), "datasets", "shop-flows.invoices")["source"]

    assert "sign_in" not in source
