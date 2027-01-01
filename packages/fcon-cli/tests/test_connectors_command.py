"""Tests of `fcon connectors check`, and of a connector package's connection in `fcon connections` (connector-packages, design decisions 4 and 5).

The package `shop-flows` 1.0, in the test's folder, reads the till package's stream "invoices" and
writes its operation "prices" through the connection `shop-till`; the till package is installed
in the flow package's `src`, with its `fcon.connectors` entry point, and accepts one key. Its
connection's sides are set by their names, `read.api-key` and `write.api-key`; testing it runs
the package's self-check, which prints a line per side, stream and operation.
"""

import io
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from database_kit import upgraded_for_tests

from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record as recorded
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEFAULT = Context("default", "system:test", "test-1")
ENCRYPTION_KEY = "Y2xpLXRlc3Qta2V5LWZvci10aGUtY29ubmVjdGlvbnM="  # a Fernet key
ACCEPTED = "r34d-k3y-0f-the-till"
REFUSED = "wr0ng-key-0f-the-till"
REASON = "the till's price user"

TILL = """
import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage, Operation, Stream


class TillConnection(fc.Settings):
    address: str = "https://till.example.test"
    api_key: fc.Secret = fc.Secret("api-key")


def check(ctx):
    if ctx.settings.api_key.reveal() != %(accepted)r:
        raise fc.Fail("the till refused the key " + ctx.settings.api_key.reveal())


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"invoice_id": "1"}], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        return fc.Outcome("applied")


package = ConnectorPackage(
    "fcon-connector-till",
    system="Till",
    connection=TillConnection,
    check=check,
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Cursor("updated_at"))],
    operations=[Operation("prices", Prices, key="sku")],
)
"""

FLOWS = """
import fcon_sdk as fc
from fcon_connector_till import package as till

invoices = fc.Dataset("invoices", source=till.stream("invoices", connection="shop-till"))
flow = fc.Flow("invoices-to-till", invoices, to=[till.operation("prices", connection="shop-till")])
"""


def write_package(parent: Path) -> Path:
    """shop-flows 1.0, laid out as `fcon new` lays out a project, with the till package installed in its `src`."""
    folder = parent / "shop-flows-1.0"
    src = folder / "src"
    (src / "shop_flows").mkdir(parents=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "shop-flows"\nversion = "1.0"\n', encoding="utf-8")
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (src / "shop_flows" / "__init__.py").write_text('"""shop-flows."""\n', encoding="utf-8")
    (src / "shop_flows" / "flows.py").write_text(FLOWS, encoding="utf-8")
    (src / "fcon_connector_till").mkdir()
    (src / "fcon_connector_till" / "__init__.py").write_text(TILL % {"accepted": ACCEPTED}, encoding="utf-8")
    info = src / "fcon_connector_till-1.2.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-till\nVersion: 1.2\n", encoding="utf-8")
    (info / "entry_points.txt").write_text("[fcon.connectors]\ntill = fcon_connector_till:package\n", encoding="utf-8")
    return folder


def record(database_url: str, folder: Path) -> None:
    """Records the definitions of the package's code in `folder`, in the tenant `default`."""
    sys.path.insert(0, str(folder / "src"))
    try:
        definitions = catalog_definitions(import_declarations("shop_flows"), package="shop-flows", version="1.0")
    finally:
        sys.path.remove(str(folder / "src"))
        for name in [each for each in sys.modules if each.startswith(("shop_flows", "fcon_connector_till"))]:
            del sys.modules[name]
    store = Store(OneConnectionEach(database_url, "fcon-test"), SystemClock(), new_id)
    recorded(store, Caller(DEFAULT, Role.OPERATOR), read_definitions(definitions))


@pytest.fixture
def package(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """An upgraded database of the test's own where shop-flows 1.0 is recorded; the package's folder."""
    upgraded_for_tests(empty_database_url)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", ENCRYPTION_KEY)
    folder = write_package(tmp_path)
    record(empty_database_url, folder)
    yield folder


def set_side(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, side: str, value: str) -> tuple[int, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(value + "\n"))
    return fcon("connections", "set-secret", "shop-till", f"{side}.api-key", "--reason", REASON)


def test_a_sides_secret_is_set_by_its_sides_name(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    code, output = set_side(fcon, monkeypatch, "write", ACCEPTED)

    assert (code, "set the secret write.api-key of shop-till." in output) == (0, True)


def test_show_lists_each_sides_setting_and_secret(package: Path, fcon: Fcon):
    _, output = fcon("connections", "show", "shop-till")

    assert [line.split()[0] for line in output.splitlines()[3:]] == [
        "read.address",
        "write.address",
        "read.api-key",
        "write.api-key",
    ]


def test_the_test_says_ok_with_a_line_per_side_stream_and_operation(
    package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    set_side(fcon, monkeypatch, "read", ACCEPTED)

    code, output = fcon("connections", "test", "shop-till", "--package", str(package))

    assert code == 0
    assert [line for line in output.splitlines() if line.startswith(("ok", "  "))] == [
        "ok: shop-till",
        "  read side: ok, signed in",
        "  write side: not configured",
        "  stream invoices: ok, read one block",
        "  operation prices: not configured, the write side is not set",
    ]


def test_a_warning_is_printed_after_the_lines(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    set_side(fcon, monkeypatch, "read", ACCEPTED)
    set_side(fcon, monkeypatch, "write", ACCEPTED)

    _, output = fcon("connections", "test", "shop-till", "--package", str(package))

    assert "warning: writes are not separated from reads: both sides use the same credentials" in output.splitlines()


def test_check_runs_the_same_test_and_exits_with_1_when_it_fails(
    package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    set_side(fcon, monkeypatch, "read", REFUSED)

    code, output = fcon("connectors", "check", "shop-till", "--package", str(package))

    assert code == 1
    assert "failed: shop-till: read side: the till refused the key ****" in output.splitlines()
    assert REFUSED not in output


def test_show_gives_the_last_tests_lines(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    set_side(fcon, monkeypatch, "read", ACCEPTED)
    fcon("connectors", "check", "shop-till", "--package", str(package))

    _, output = fcon("connections", "show", "shop-till")

    assert output.splitlines()[2:4] == ["  read side: ok, signed in", "  write side: not configured"]
