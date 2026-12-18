"""Datasets and routes declared through a connector package's stream or operation (spec: connector-packages; design decision 2).

A dataset takes its stream's key, change and shape when it gives none, and its own win; a route
through an operation is named after it.
"""

import pytest

import fcon_sdk as fc
from fcon_sdk.core.shape import ShapeField
from fcon_sdk.kit import ConnectorPackage

pytestmark = pytest.mark.usefixtures("installed")


def test_a_dataset_reading_a_stream_takes_its_key_change_and_shape(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"))

    assert (invoices.key, invoices.change) == ("invoice_id", fc.Cursor("updated_at"))
    assert invoices.declared_shape == (ShapeField("invoice_id", "text"), ShapeField("total", "number"))


def test_a_datasets_own_key_wins_over_the_streams(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"), key="invoice_number")

    assert invoices.key == "invoice_number"


def test_a_datasets_own_change_and_shape_win_over_the_streams(till: ConnectorPackage):
    invoices = fc.Dataset(
        "invoices", till.stream("invoices", connection="shop-till"), change=fc.Full(), shape={"invoice_id": int}
    )

    assert (invoices.change, invoices.declared_shape) == (fc.Full(), (ShapeField("invoice_id", "integer"),))


def test_a_route_through_an_operation_is_named_after_it(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"))

    flow = fc.Flow("prices-sync", invoices, to=[till.operation("prices", connection="shop-till")])

    assert [route.name for route in flow.routes] == ["prices"]
