"""Datasets and routes declared through a connector package's stream or operation (spec: connector-packages; design decision 2).

A dataset takes its stream's key, change and shape when it gives none, and its own win; a route
through an operation is named after it.
"""

from collections.abc import Iterator, Sequence

import pytest

import fcon_sdk as fc
from fcon_sdk.core.shape import ShapeField
from fcon_sdk.kit import ConnectorPackage, Stream

from .conftest import Invoices

pytestmark = pytest.mark.usefixtures("installed")


def test_a_dataset_reading_a_stream_takes_its_key_change_and_shape(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"))

    assert (invoices.key, invoices.change) == ("invoice_id", fc.Cursor("updated_at"))
    assert invoices.declared_shape == (ShapeField("invoice_id", "text"), ShapeField("total", "number"))


def test_a_datasets_own_key_wins_over_the_streams(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"), key="invoice_number")

    assert invoices.key == "invoice_number"


class FetchedInvoices(Invoices):
    """The till's invoices, which can also be fetched by the stream's key."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


def test_a_pushed_datasets_own_key_is_refused_over_a_stream_that_fetches_by_its_key(till: ConnectorPackage):
    stream = till.own_stream(Stream("invoices", FetchedInvoices, based_on="invoices"), connection="shop-till")

    with pytest.raises(fc.FlowCodeError) as refused:
        fc.Dataset("invoices", stream, key="invoice_number", change=fc.Events())

    assert refused.value.code == "key-not-the-streams"


def test_a_polled_datasets_own_key_is_refused_with_webhooks_over_a_stream_that_fetches_by_its_key(
    till: ConnectorPackage,
):
    stream = till.own_stream(Stream("invoices", FetchedInvoices, based_on="invoices"), connection="shop-till")

    with pytest.raises(fc.FlowCodeError) as refused:
        fc.Dataset("invoices", stream, key="invoice_number", change=fc.Cursor("updated_at"), pushes=fc.Events())

    assert refused.value.code == "key-not-the-streams"


def test_a_polled_datasets_own_key_is_refused_with_a_comparison_over_a_stream_that_fetches_by_its_key(
    till: ConnectorPackage,
):
    """A comparison asks the source by key too: by another key a record would be "not there" (convention 21)."""
    stream = till.own_stream(Stream("invoices", FetchedInvoices, based_on="invoices"), connection="shop-till")

    with pytest.raises(fc.FlowCodeError) as refused:
        fc.Dataset(
            "invoices", stream, key="invoice_number", change=fc.Cursor("updated_at"), compare=fc.Compare("0 2 * * *")
        )

    assert refused.value.code == "key-not-the-streams"


def test_a_datasets_own_change_and_shape_win_over_the_streams(till: ConnectorPackage):
    invoices = fc.Dataset(
        "invoices", till.stream("invoices", connection="shop-till"), change=fc.Full(), shape={"invoice_id": int}
    )

    assert (invoices.change, invoices.declared_shape) == (fc.Full(), (ShapeField("invoice_id", "integer"),))


def test_a_route_through_an_operation_is_named_after_it(till: ConnectorPackage):
    invoices = fc.Dataset("invoices", till.stream("invoices", connection="shop-till"))

    flow = fc.Flow("prices-sync", invoices, to=[till.operation("prices", connection="shop-till")])

    assert [route.name for route in flow.routes] == ["prices"]
