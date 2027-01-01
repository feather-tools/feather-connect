"""Testing a connector package's connection runs the package's self-check (connector-packages, design decision 5).

The flow package reads the till package's stream "invoices" and writes its operation "prices"
through the connection `shop-till`; the till package, installed beside it with its
`fcon.connectors` entry point, signs in with a key it accepts, reads a block, checks a price
without keeping it, and has no write that changes nothing for its operation "stock"; the flow's
dataset "invoices" checks its own reads (http-connector, "Testing the connection"). The
self-check is handed both sides' values; its lines are kept with the connection's last test.
"""

import logging
import secrets
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from connections_kit import KEY_TEXT, REASON

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connections.changing import Target, set_secret
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import SHARED_CREDENTIALS
from fcon_server.connections.testing import run_connection_test
from fcon_server.connections.viewing import show_connection
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.hosts import HostedCode

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
READ_KEY = "r34d-k3y-0f-the-till"
WRITE_KEY = "wr1te-k3y-0f-the-till"
TILL = "shop-till"

TILL_PACKAGE = """
import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage, Operation, Stream

ACCEPTED = (%(read)r, %(write)r)


class TillConnection(fc.Settings):
    address: str = "https://till.example.test"
    api_key: fc.Secret = fc.Secret("api-key")


def _signed_in(ctx):
    if ctx.settings.api_key.reveal() not in ACCEPTED:
        raise fc.Fail("the till refused the key " + ctx.settings.api_key.reveal())


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        _signed_in(ctx)
        yield fc.Block([{"invoice_id": "1"}], last=True)

    def check_read(self, ctx):
        _signed_in(ctx)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        raise AssertionError("the self-check never writes")


package = ConnectorPackage(
    "fcon-connector-till",
    system="Till",
    connection=TillConnection,
    check=_signed_in,
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Cursor("updated_at"))],
    operations=[Operation("prices", Prices, key="sku", check_write=_signed_in), Operation("stock", Prices, key="sku")],
)
"""

FLOWS = """
import fcon_sdk as fc
from %(till)s import package as till

invoices = fc.Dataset("invoices", source=till.stream("invoices", connection="shop-till"))
flow = fc.Flow("invoices-to-till", invoices, to=[till.operation("prices", connection="shop-till")])
"""


@pytest.fixture
def code(record_package: Callable[[str], HostedCode], tmp_path: Path) -> HostedCode:
    """The flow package recorded, with the till package installed beside it."""
    till = f"till_{secrets.token_hex(4)}"
    (tmp_path / f"{till}.py").write_text(TILL_PACKAGE % {"read": READ_KEY, "write": WRITE_KEY}, encoding="utf-8")
    info = tmp_path / "fcon_connector_till-1.2.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-till\nVersion: 1.2\n", encoding="utf-8")
    (info / "entry_points.txt").write_text(f"[fcon.connectors]\ntill = {till}:package\n", encoding="utf-8")
    return record_package(FLOWS % {"till": till})


def operator(tenant: Context) -> Caller:
    return Caller(replace(tenant, reason=REASON), Role.OPERATOR)


def given(store: Store, tenant: Context, side: str, value: str) -> None:
    set_secret(store, operator(tenant), Target(TILL, f"{side}.api-key"), value, key=KEY)


def test_both_sides_set_give_a_line_each(store: Store, tenant: Context, code: HostedCode):
    given(store, tenant, "read", READ_KEY)
    given(store, tenant, "write", WRITE_KEY)

    ending = run_connection_test(store, operator(tenant), TILL, code, KEY)

    assert (ending.outcome, ending.lines) == (
        "ok",
        (
            CheckLine("side", "read", "ok"),
            CheckLine("side", "write", "ok"),
            CheckLine("stream", "invoices", "ok"),
            CheckLine("operation", "prices", "ok"),
            CheckLine("operation", "stock", "not_tried", "it can't be checked without writing"),
            CheckLine("dataset", "invoices", "ok"),
        ),
    )


def test_only_the_read_side_set_leaves_the_write_side_not_configured(store: Store, tenant: Context, code: HostedCode):
    given(store, tenant, "read", READ_KEY)

    ending = run_connection_test(store, operator(tenant), TILL, code, KEY)

    assert (ending.outcome, ending.lines[1]) == ("ok", CheckLine("side", "write", "not_configured"))


def test_both_sides_with_the_same_key_are_warned_about(store: Store, tenant: Context, code: HostedCode):
    given(store, tenant, "read", READ_KEY)
    given(store, tenant, "write", READ_KEY)

    ending = run_connection_test(store, operator(tenant), TILL, code, KEY)

    assert (ending.outcome, ending.lines[-1]) == ("ok", SHARED_CREDENTIALS)


def test_a_side_the_till_refuses_fails_the_test_its_key_masked(store: Store, tenant: Context, code: HostedCode):
    given(store, tenant, "read", "a-wr0ng-key-0f-the-till")

    ending = run_connection_test(store, operator(tenant), TILL, code, KEY)

    assert (ending.outcome, ending.reason) == ("failed", "read side: the till refused the key ****")


def test_the_lines_are_kept_with_the_last_test(store: Store, tenant: Context, code: HostedCode):
    given(store, tenant, "read", READ_KEY)

    ending = run_connection_test(store, operator(tenant), TILL, code, KEY)

    last = show_connection(store, operator(tenant), TILL).last_test
    assert last is not None and last.lines == ending.lines


def test_one_line_is_logged_per_self_check_with_each_lines_outcome_never_a_value(
    store: Store, tenant: Context, code: HostedCode, caplog: pytest.LogCaptureFixture
):
    given(store, tenant, "read", "a-wr0ng-key-0f-the-till")
    caplog.set_level(logging.INFO)

    run_connection_test(store, operator(tenant), TILL, code, KEY)

    (line,) = [record.getMessage() for record in caplog.records if record.name == "fcon.connectors"]
    assert line == (
        f"tenant {tenant.tenant_id}: {tenant.actor} self-checked shop-till with fcon-connector-till: failed: "
        "read side failed, write side not_configured, stream invoices not_tried, "
        "operation prices not_configured, operation stock not_configured, dataset invoices not_tried"
    )
    assert "a-wr0ng-key-0f-the-till" not in caplog.text
