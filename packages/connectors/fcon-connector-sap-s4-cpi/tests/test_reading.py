"""What every stream's read logs, and how a related record SAP gave in the wrong shape fails (design 5; task 3.12).

Spec: sap-s4-cpi-connector, "A refused read says who refused it"; design.md, Threats (no record
value is logged).
"""

import logging
from typing import cast

import pytest

from fcon_connector_sap_s4_cpi import package
from fcon_connector_sap_s4_cpi.products import ProductSource
from fcon_sdk.changes import Block, Fail
from fcon_sdk.connectors import Context

from .conftest import FakeContext, MakeContext, odata, odata_error, refusal
from .test_products import espresso_machine


def _read(ctx: FakeContext) -> list[Block]:
    return list(package.stream("products", connection="shop-erp").read(cast(Context, ctx), None))


def test_a_reads_start_is_logged_with_its_correlation_id(context: MakeContext, caplog: pytest.LogCaptureFixture):
    ctx = context(lambda _: odata([]))
    caplog.set_level(logging.INFO, "fcon.flow.products")

    _read(ctx)

    correlation_id = ctx.http.calls[0].headers["X-Correlation-Id"]
    assert caplog.messages == [f"reading the products through shop-erp, correlation id {correlation_id}"]


def test_a_failed_read_is_logged_naming_the_connection_the_stream_and_who_refused(
    context: MakeContext, caplog: pytest.LogCaptureFixture
):
    ctx = context(lambda _: refusal(403, odata_error("No authorization for API_PRODUCT_SRV"), "sap"))
    caplog.set_level(logging.INFO, "fcon.flow.products")

    with pytest.raises(Fail):
        _read(ctx)

    correlation_id = ctx.http.calls[0].headers["X-Correlation-Id"]
    assert caplog.records[-1].levelname == "WARNING"
    assert caplog.messages[-1] == (
        f"reading the products through shop-erp failed, correlation id {correlation_id}: "
        "SAP refused reading the products: No authorization for API_PRODUCT_SRV"
    )


def test_no_record_value_is_logged(context: MakeContext, caplog: pytest.LogCaptureFixture):
    ctx = context(lambda _: odata([espresso_machine()]))
    caplog.set_level(logging.DEBUG)

    _read(ctx)

    assert not [message for message in caplog.messages if "FG-1001" in message or "Espresso" in message]


@pytest.mark.parametrize(
    "given", [[], {"results": "none"}, {"results": [1]}], ids=["a-list", "results-not-a-list", "a-record-not-an-object"]
)
def test_related_records_in_the_wrong_shape_fail_naming_the_navigation(context: MakeContext, given: object):
    ctx = context(lambda _: odata([espresso_machine(to_ProductSalesTax=given)]))

    with pytest.raises(Fail, match="SAP gave a to_ProductSalesTax that is not a list of records"):
        _read(ctx)


def test_a_stream_the_connections_test_tries_logs_the_connection_being_tested(
    context: MakeContext, caplog: pytest.LogCaptureFixture
):
    ctx = context(lambda _: odata([]), name="stream-products")
    caplog.set_level(logging.INFO, "fcon.flow.stream-products")

    list(ProductSource().read(cast(Context, ctx), None))

    assert caplog.messages[0].startswith("reading the products through the connection being tested, correlation id ")
