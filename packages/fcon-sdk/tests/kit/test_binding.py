"""Binding a connector package's stream or operation by its name (spec: connector-packages; design decisions 2 and 3).

A flow sets only what the package lets it set, can add a stream or operation of its own or build
on one, and gets today's `Source` or `Destination`, carrying its binding; the version is the
installed distribution's.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import Binding, ConnectorPackage, Operation, Stream

from .conftest import TILL, Invoices, Prices, TillConnection

pytestmark = pytest.mark.usefixtures("installed")


def refusal(call: object, *args: object, **kwargs: object) -> fc.FlowCodeError:
    assert callable(call)
    with pytest.raises(fc.FlowCodeError) as refused:
        call(*args, **kwargs)
    return refused.value


def test_a_stream_bound_by_its_name_is_a_source_of_its_class(till: ConnectorPackage):
    source = till.stream("invoices", connection="shop-till")

    assert isinstance(source, Invoices)


def test_a_bound_stream_reads_through_the_connection_it_is_given_with_the_packages_settings(till: ConnectorPackage):
    source = till.stream("invoices", connection="shop-till")

    assert (source.connection, source.settings) == ("shop-till", TillConnection)


def test_a_bound_stream_carries_its_binding_on_the_read_side(till: ConnectorPackage):
    binding = till.stream("invoices", connection="shop-till").binding

    assert isinstance(binding, Binding)
    assert (binding.package.name, binding.version, binding.kind, binding.name, binding.side) == (
        TILL,
        "1.2",
        "stream",
        "invoices",
        "read",
    )
    assert (binding.own, binding.based_on) == (False, None)


def test_the_version_is_the_one_installed_when_the_stream_is_bound(till: ConnectorPackage, installed: Path):
    (installed / "fcon_connector_till-1.2.dist-info").rename(installed / "fcon_connector_till-1.3.dist-info")
    (installed / "fcon_connector_till-1.3.dist-info" / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {TILL}\nVersion: 1.3\n", encoding="utf-8"
    )

    binding = till.stream("invoices", connection="shop-till").binding

    assert binding is not None and binding.version == "1.3"


def test_a_stream_is_made_with_its_defaults_and_the_options_the_flow_sets(till: ConnectorPackage):
    source = till.stream("invoices", connection="shop-till", lookback="1h")

    assert isinstance(source, Invoices)
    assert (source.page_size, source.lookback) == (200, "1h")


def test_an_operation_bound_by_its_name_is_a_destination_named_after_it(till: ConnectorPackage):
    destination = till.operation("prices", connection="shop-till", pricebook="Outlet")

    assert isinstance(destination, Prices)
    assert (destination.name, destination.pricebook, destination.batch_size) == ("prices", "Outlet", 50)


def test_a_bound_operation_carries_its_binding_on_the_write_side(till: ConnectorPackage):
    destination = till.operation("prices", connection="shop-till")

    assert destination.binding is not None
    assert (destination.binding.kind, destination.binding.name, destination.binding.side) == (
        "operation",
        "prices",
        "write",
    )
    assert (destination.connection, destination.settings) == ("shop-till", TillConnection)


def test_an_option_the_package_does_not_let_a_flow_set_is_refused_naming_the_ones_it_does(till: ConnectorPackage):
    refused = refusal(till.operation, "prices", connection="shop-till", pricebook="Retail", batch_size=50)

    assert refused.code == "option-not-overridable"
    assert refused.message == "the operation prices does not let a flow set batch_size"
    assert refused.fix == "A flow can set: pricebook."


def test_a_stream_or_operation_that_lets_a_flow_set_nothing_says_so():
    package = ConnectorPackage(
        TILL, system="Till", connection=TillConnection, operations=[Operation("prices", Prices, key="sku")]
    )

    refused = refusal(package.operation, "prices", connection="shop-till", batch_size=50)

    assert refused.fix == "A flow can set none of its options."


@pytest.mark.parametrize(
    ("kind", "name", "fix"),
    [
        ("stream", "refunds", "Use one of: invoices; or add the flow's own with own_stream."),
        ("operation", "stock", "Use one of: prices; or add the flow's own with own_operation."),
    ],
)
def test_a_stream_or_operation_the_package_does_not_offer_is_refused(
    till: ConnectorPackage, kind: str, name: str, fix: str
):
    refused = refusal(getattr(till, kind), name, connection="shop-till")

    assert refused.code == f"no-such-{kind}"
    assert refused.message == f"{TILL} offers no {kind} {name}"
    assert refused.fix == fix


def test_a_package_that_offers_no_operation_says_to_add_the_flows_own():
    package = ConnectorPackage(TILL, system="Till", connection=TillConnection)

    assert refusal(package.operation, "prices", connection="shop-till").fix == (
        "Or add the flow's own with own_operation."
    )


def test_a_package_that_is_not_installed_is_refused():
    package = ConnectorPackage("fcon-connector-kiosk", system="Kiosk", connection=TillConnection)

    refused = refusal(package.own_stream, Stream("orders", Invoices, key="id", change=fc.Full()), connection="kiosk")

    assert refused.code == "package-not-installed"
    assert refused.fix == "Install it in the flow package's environment, such as uv add fcon-connector-kiosk."


def test_a_refused_binding_logs_one_line_without_the_values_given(
    till: ConnectorPackage, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="fcon.connectors")

    refusal(till.operation, "prices", connection="shop-till", batch_size=4711)

    assert [(record.name, record.levelname) for record in caplog.records] == [("fcon.connectors", "WARNING")]
    line = caplog.records[0].getMessage()
    assert line == (
        f"refused binding the operation prices of {TILL}: option-not-overridable: "
        "the operation prices does not let a flow set batch_size"
    )
    assert "4711" not in line


class Refunds(fc.Source):
    """The flow's own read of the till's refunds."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


def test_the_flows_own_stream_is_bound_on_the_packages_connection(till: ConnectorPackage):
    source = till.own_stream(Stream("refunds", Refunds, key="refund_id", change=fc.Full()), connection="shop-till")

    assert source.binding is not None
    assert (source.binding.name, source.binding.own, source.binding.based_on) == ("refunds", True, None)
    assert (source.connection, source.settings) == ("shop-till", TillConnection)


class Stock(fc.Destination):
    """The flow's own write of the till's stock counts."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        return fc.Outcomes.all_applied(block)


def test_the_flows_own_operation_is_bound_on_the_packages_connection(till: ConnectorPackage):
    destination = till.own_operation(Operation("stock", Stock, key="sku"), connection="shop-till")

    assert destination.binding is not None
    assert (destination.name, destination.binding.own, destination.binding.side) == ("stock", True, "write")


class LiveInvoices(Invoices):
    """The till's invoices without its test invoices: the flow's own, built on the package's."""

    def __init__(self, page_size: int = 100, lookback: str = "10m", skip_tests: bool = True) -> None:
        super().__init__(page_size, lookback)
        self.skip_tests = skip_tests


def test_a_stream_built_on_the_packages_keeps_its_key_change_and_defaults(till: ConnectorPackage):
    source = till.own_stream(Stream("invoices", LiveInvoices, based_on="invoices"), connection="shop-till")

    assert isinstance(source, LiveInvoices) and source.page_size == 200
    assert source.binding is not None
    assert (source.binding.key, source.binding.change) == ("invoice_id", fc.Cursor("updated_at"))
    assert (source.binding.own, source.binding.based_on) == (True, "invoices")


def test_a_stream_built_on_the_packages_gives_its_own_key_and_defaults(till: ConnectorPackage):
    own = Stream("invoices", LiveInvoices, key="invoice_number", defaults={"page_size": 20}, based_on="invoices")

    source = till.own_stream(own, connection="shop-till")

    assert isinstance(source, LiveInvoices) and source.page_size == 20
    assert source.binding is not None and source.binding.key == "invoice_number"


class OutletPrices(Prices):
    """The till's prices for the outlet's price list: the flow's own, built on the package's."""


def test_an_operation_built_on_the_packages_keeps_its_key_and_defaults(till: ConnectorPackage):
    destination = till.own_operation(
        Operation("outlet-prices", OutletPrices, based_on="prices"), connection="shop-till"
    )

    assert isinstance(destination, OutletPrices)
    assert (destination.name, destination.pricebook) == ("outlet-prices", "Retail")
    assert destination.binding is not None
    assert (destination.binding.key, destination.binding.side, destination.binding.based_on) == (
        "sku",
        "write",
        "prices",
    )


def test_building_on_a_stream_the_package_does_not_offer_is_refused(till: ConnectorPackage):
    refused = refusal(till.own_stream, Stream("refunds", Refunds, based_on="refunds"), connection="shop-till")

    assert (refused.code, refused.message) == ("no-such-stream", f"{TILL} offers no stream refunds")


class SwitchingPrices(Prices):
    """Prices that replace the price list whole when the flow asks, though the class says it upserts."""

    def __init__(self, name: str, whole: bool = False) -> None:
        super().__init__(name)
        if whole:
            self.write_mode = "replace_slice"


def test_an_operation_bound_to_write_otherwise_than_its_class_says_is_refused():
    package = ConnectorPackage(
        TILL,
        system="Till",
        connection=TillConnection,
        operations=[Operation("prices", SwitchingPrices, key="sku", overridable=("whole",))],
    )

    refused = refusal(package.operation, "prices", connection="shop-till", whole=True)

    assert (refused.code, refused.where) == ("write-mode-changed", "operation prices")
    assert refused.message == "it writes 'replace_slice', though its class says 'upsert'"
