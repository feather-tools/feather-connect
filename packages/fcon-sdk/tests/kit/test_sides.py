"""A connection's side, checked before a bound connector's first call (connector-packages, design decision 4)."""

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage
from fcon_sdk.kit.sides import check_side, is_side_set

from .conftest import Prices

pytestmark = pytest.mark.usefixtures("installed")

NOTHING: dict[str, dict[str, object]] = {}


def refusal(connector: fc.Source | fc.Destination) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as refused:
        check_side(connector, NOTHING, {})
    return refused.value


def test_a_stream_with_no_value_of_the_read_side_is_refused(till: ConnectorPackage):
    assert refusal(till.stream("invoices", connection="shop-till")).code == "read-not-configured"


def test_an_operation_with_no_value_of_the_write_side_is_refused(till: ConnectorPackage):
    assert refusal(till.operation("prices", connection="shop-till")).code == "write-not-configured"


def test_the_refusal_says_the_side_is_not_configured_naming_the_connection(till: ConnectorPackage):
    refused = refusal(till.operation("prices", connection="shop-till"))

    assert (refused.message, refused.where) == ("write not configured", "connection shop-till")


def test_the_refusal_says_how_to_set_the_side(till: ConnectorPackage):
    assert (
        'fcon connections set-secret shop-till write.<secret> --reason "..."'
        in refusal(till.operation("prices", connection="shop-till")).fix
    )


def test_the_refusal_says_how_to_set_a_setting_of_the_side(till: ConnectorPackage):
    assert (
        'fcon connections set shop-till write.<setting> <value> --reason "..."'
        in refusal(till.operation("prices", connection="shop-till")).fix
    )


@pytest.mark.parametrize(
    ("settings", "secrets"),
    [
        ({"environment": {"address": "https://till.example.test"}}, {}),
        ({}, {"api-key": "k3y"}),
        ({"project": {"x": 1}}, {}),
    ],
    ids=["a setting", "a secret", "the project's"],
)
def test_a_side_given_any_value_is_set(settings: dict[str, dict[str, object]], secrets: dict[str, str]):
    assert is_side_set(settings, secrets)


def test_a_side_given_empty_layers_is_not_set():
    assert not is_side_set({"environment": {}, "project": {}}, {})


def test_a_connector_of_no_package_is_never_refused():
    check_side(Prices("prices"), NOTHING, {})
