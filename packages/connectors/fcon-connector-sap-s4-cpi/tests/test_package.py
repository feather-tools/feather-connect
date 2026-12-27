"""The SAP S4 CPI connector package as a flow package's host finds it (spec: sap-s4-cpi-connector; ADR 0041, 0047).

The `fcon.connectors` entry point gives the package object, shown as "Connector for SAP S/4HANA
through SAP Integration Suite (CPI)"; its connection signs in with OAuth2 client credentials, and
its streams "products" and "prices" are read by change time with a look-back of ten minutes.
"""

from datetime import timedelta

import pytest

import fcon_sdk as fc
from fcon_connector_sap_s4_cpi import SapS4CpiSettings, package
from fcon_sdk.boundary.self_check import installed_package
from fcon_sdk.change_detection import Cursor
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit import OAuth2


def test_the_entry_point_gives_the_connector_for_sap_s4hana_through_cpi():
    found = installed_package("fcon-connector-sap-s4-cpi")

    assert (found, found.display_name) == (
        package,
        "Connector for SAP S/4HANA through SAP Integration Suite (CPI)",
    )


def test_the_connection_signs_in_with_client_credentials_sent_to_its_base_address_only():
    assert package.sign_in == OAuth2(
        grant="client_credentials",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        base_url="base_url",
        write_uses_read_client=True,
    )


def test_a_side_given_its_addresses_reads_in_english_the_condition_type_ppr0():
    side = SapS4CpiSettings.resolve(
        environment={
            "base_url": "https://tenant.it-cpi.example.test",
            "token_url": "https://tenant.auth.example.test/oauth/token",
            "client_id": "fcon-read",
        },
        secrets={"client-secret": "a-secret"},
    ).values

    assert isinstance(side, SapS4CpiSettings)
    assert (side.language, side.condition_type) == ("EN", "PPR0")
    assert isinstance(side.client_secret, fc.Secret) and side.client_secret.reveal() == "a-secret"


def test_the_products_are_read_by_their_change_time_with_a_ten_minute_look_back():
    source = package.stream("products", connection="shop-erp")

    assert source.binding is not None
    assert source.binding.change == Cursor("LastChangeDateTime", timedelta(minutes=10))


def test_the_prices_are_read_by_sap_s_day_count_with_a_ten_minute_look_back():
    source = package.stream("prices", connection="shop-erp")

    assert source.binding is not None
    assert source.binding.change == Cursor("NumberOfDaysSinceLastChange", timedelta(minutes=10))


def test_the_prices_are_keyed_by_their_five_part_key():
    source = package.stream("prices", connection="shop-erp", sales_area="1000/10")

    assert source.binding is not None and source.binding.key == "PriceKey"


def test_a_flow_cannot_set_an_option_on_the_products():
    with pytest.raises(FlowCodeError):
        package.stream("products", connection="shop-erp", sales_area="1000/10")


def test_the_package_reads_by_change_time_in_full_and_by_events():
    assert package.capabilities.read_modes == ("cursor", "full", "events")
