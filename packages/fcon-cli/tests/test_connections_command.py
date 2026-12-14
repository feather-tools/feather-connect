"""Tests of `fcon connections list|show|set|clear|set-secret|test` (connection-secrets decision 9).

They act as `system:cli` in the tenant `default`, with FCON_ENCRYPTION_KEY for secrets. The package
`shop-flows` 1.0, in the test's folder, reads its dataset `prices` through the connection
`erp-prices`: a base address the code gives, a client id it does not, and the secret
`erp-api-key`; its source's test accepts one key. Every refusal goes through the error helper,
exit code 2; a failed test exits with 1.
"""

import io
import os
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from fcon_cli import problems
from fcon_cli.connections import read_secret
from fcon_cli.problems import ProblemError
from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record as recorded
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEFAULT = Context("default", "system:test", "test-1")
ENCRYPTION_KEY = "Y2xpLXRlc3Qta2V5LWZvci10aGUtY29ubmVjdGlvbnM="  # a Fernet key
ACCEPTED = "k3y-0f-the-trial"
REFUSED = "wr0ng-key-0f-the-trial"
CODE_ADDRESS = "https://erp.example.test/api"
TEST_ADDRESS = "https://erp-test.example.test/api"
REASON = "point the trial at the test system"

PYPROJECT = """[project]
name = "shop-flows"
version = "%(version)s"
"""

FLOWS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource


class ErpSettings(fc.Settings):
    base_address: str = %(address)r
    client_id: str
    api_key: fc.Secret = fc.Secret("erp-api-key")


class Prices(MemorySource):
    %(connection)s
    settings = ErpSettings

    def test(self, ctx):
        ctx.log.info("signing in with %%s", ctx.settings.api_key.reveal())
        if ctx.settings.api_key.reveal() != %(accepted)r:
            raise fc.Fail("the ERP refused the key " + ctx.settings.api_key.reveal())


class Untested(MemorySource):
    connection = "erp-untested"


prices = fc.Dataset("prices", source=Prices([], key="id"), key="id", change=fc.Full())
prices_flow = fc.Flow("prices-out", prices, to=[MemoryDestination("prices-destination")])
notes = fc.Dataset("notes", source=Untested([], key="id"), key="id", change=fc.Full())
"""


def write_package(parent: Path, version: str = "1.0", *, connection: str | None = "erp-prices") -> Path:
    """shop-flows at `version`, laid out as `fcon new` lays out a project, its source on `connection`."""
    folder = parent / f"shop-flows-{version}"
    (folder / "src" / "shop_flows").mkdir(parents=True)
    (folder / "pyproject.toml").write_text(PYPROJECT % {"version": version}, encoding="utf-8")
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (folder / "src" / "shop_flows" / "__init__.py").write_text('"""shop-flows."""\n', encoding="utf-8")
    code = FLOWS % {
        "address": CODE_ADDRESS,
        "accepted": ACCEPTED,
        "connection": "pass" if connection is None else f"connection = {connection!r}",
    }
    (folder / "src" / "shop_flows" / "flows.py").write_text(code, encoding="utf-8")
    return folder


def record(database_url: str, folder: Path, version: str) -> None:
    """Records the definitions of the package's code in `folder` at `version`, in the tenant `default`."""
    sys.path.insert(0, str(folder / "src"))
    try:
        definitions = catalog_definitions(import_declarations("shop_flows"), package="shop-flows", version=version)
    finally:
        sys.path.remove(str(folder / "src"))
        for name in [each for each in sys.modules if each.startswith("shop_flows")]:
            del sys.modules[name]
    store = Store(OneConnectionEach(database_url, "fcon-test"), SystemClock(), new_id)
    recorded(store, Caller(DEFAULT, Role.DEVELOPER), read_definitions(definitions))


@pytest.fixture
def package(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """An upgraded database of the test's own where shop-flows 1.0 is recorded; the package's folder."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", ENCRYPTION_KEY)
    folder = write_package(tmp_path)
    record(empty_database_url, folder, "1.0")
    yield folder


def stdin(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def ready(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    """The client id every sign-in needs, and the key given, so a test signs in."""
    assert fcon("connections", "set", "erp-prices", "client_id", "trial", "--reason", REASON)[0] == 0
    assert set_secret(fcon, monkeypatch, key)[0] == 0


def set_secret(fcon: Fcon, monkeypatch: pytest.MonkeyPatch, value: str) -> tuple[int, str]:
    stdin(monkeypatch, value + "\n")
    return fcon("connections", "set-secret", "erp-prices", "erp-api-key", "--reason", REASON)


def table(output: str, heading: str) -> dict[str, list[str]]:
    """The rows under the line starting with `heading`, by their first column."""
    lines = output.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(heading))
    return {
        row.split("  ")[0]: [cell.strip() for cell in row.split("  ") if cell.strip()] for row in lines[start + 1 :]
    }


def error_line(output: str) -> str:
    """The error helper's first line in what a command printed, after its log lines."""
    return next(line for line in output.splitlines() if line.startswith("error:"))


def now_to_the_minute() -> str:
    return f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC"


# -- list ---------------------------------------------------------------------


@pytest.mark.usefixtures("package")
def test_the_list_shows_a_connection_what_uses_it_its_counts_and_no_test_yet(fcon: Fcon):
    code, output = fcon("connections", "list")

    assert (code, output.splitlines()[0].split()) == (
        0,
        ["CONNECTION", "USED", "BY", "SETTINGS", "SECRETS", "LAST", "TEST"],
    )
    assert table(output, "CONNECTION")["erp-prices"] == [
        "erp-prices",
        "shop-flows.prices",
        "1 of 2 set",
        "0 of 1 set",
        "no test yet",
    ]


def test_the_list_notes_a_connection_no_longer_in_the_code(package: Path, fcon: Fcon):
    assert fcon("connections", "set", "erp-prices", "client_id", "trial", "--reason", REASON)[0] == 0
    record(os.environ["FCON_DATABASE_URL"], write_package(package.parent, "1.1", connection=None), "1.1")

    _, output = fcon("connections", "list")

    assert table(output, "CONNECTION")["erp-prices"][1] == "no longer in the code"


def test_the_list_shows_the_last_test_failed_with_its_time_and_reason(
    package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    ready(fcon, monkeypatch, REFUSED)
    fcon("connections", "test", "erp-prices", "--package", str(package))

    _, output = fcon("connections", "list")

    assert (
        table(output, "CONNECTION")["erp-prices"][-1] == f"failed {now_to_the_minute()}: the ERP refused the key ****"
    )


# -- show ---------------------------------------------------------------------


@pytest.mark.usefixtures("package")
def test_show_names_the_connection_and_what_uses_it(fcon: Fcon):
    code, output = fcon("connections", "show", "erp-prices")

    assert (code, output.splitlines()[0]) == (0, "erp-prices, used by shop-flows.prices")


@pytest.mark.usefixtures("package")
def test_show_says_there_is_no_test_yet(fcon: Fcon):
    _, output = fcon("connections", "show", "erp-prices")

    assert output.splitlines()[1] == "last test: no test yet"


@pytest.mark.usefixtures("package")
def test_show_gives_the_codes_value_from_the_code_at_version_0(fcon: Fcon):
    _, output = fcon("connections", "show", "erp-prices")

    assert output.splitlines()[2].split() == ["SETTING", "VALUE", "SOURCE", "VERSION"]
    assert table(output, "SETTING")["base_address"] == ["base_address", CODE_ADDRESS, "code", "0"]


@pytest.mark.usefixtures("package")
def test_show_gives_a_setting_neither_sets_as_not_set(fcon: Fcon):
    _, output = fcon("connections", "show", "erp-prices")

    assert table(output, "SETTING")["client_id"] == ["client_id", "not set", "none", "0"]


@pytest.mark.usefixtures("package")
def test_show_gives_the_operators_value_with_who_and_when(fcon: Fcon):
    fcon("connections", "set", "erp-prices", "base_address", TEST_ADDRESS, "--reason", REASON)

    _, output = fcon("connections", "show", "erp-prices")

    assert table(output, "SETTING")["base_address"] == [
        "base_address",
        TEST_ADDRESS,
        f"operator: system:cli, {now_to_the_minute()}",
        "1",
    ]


@pytest.mark.usefixtures("package")
def test_show_gives_a_secret_not_set_by_its_name(fcon: Fcon):
    _, output = fcon("connections", "show", "erp-prices")

    assert table(output, "SETTING")["erp-api-key"] == ["erp-api-key", "Not set", "none", "0"]


@pytest.mark.usefixtures("package")
def test_show_gives_a_secret_set_as_set_never_its_value(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    set_secret(fcon, monkeypatch, ACCEPTED)

    _, output = fcon("connections", "show", "erp-prices")

    assert table(output, "SETTING")["erp-api-key"] == [
        "erp-api-key",
        "Set",
        f"operator: system:cli, {now_to_the_minute()}",
        "1",
    ]
    assert ACCEPTED not in output


def test_show_gives_the_last_test_ok_with_its_time(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    ready(fcon, monkeypatch, ACCEPTED)
    fcon("connections", "test", "erp-prices", "--package", str(package))

    _, output = fcon("connections", "show", "erp-prices")

    assert output.splitlines()[1] == f"last test: ok {now_to_the_minute()}"


def test_show_names_a_connection_no_longer_in_the_code(package: Path, fcon: Fcon):
    fcon("connections", "set", "erp-prices", "client_id", "trial", "--reason", REASON)
    record(os.environ["FCON_DATABASE_URL"], write_package(package.parent, "1.1", connection=None), "1.1")

    _, output = fcon("connections", "show", "erp-prices")

    assert output.splitlines()[0] == "erp-prices, no longer in the code"


@pytest.mark.usefixtures("package")
def test_show_refuses_a_connection_the_code_does_not_name(fcon: Fcon):
    code, output = fcon("connections", "show", "erp-orders")

    assert (code, error_line(output)) == (
        2,
        "error: no connector in the code names the connection erp-orders: see the list of connections.",
    )


# -- set and clear --------------------------------------------------------------


@pytest.mark.usefixtures("package")
def test_set_says_what_it_set_and_the_version_now(fcon: Fcon):
    code, output = fcon("connections", "set", "erp-prices", "base_address", TEST_ADDRESS, "--reason", REASON)

    assert (code, output.splitlines()[0]) == (
        0,
        f"set the base_address of erp-prices to {TEST_ADDRESS}, now at version 1.",
    )


@pytest.mark.usefixtures("package")
def test_set_without_a_reason_is_refused(fcon: Fcon):
    code, output = fcon("connections", "set", "erp-prices", "base_address", TEST_ADDRESS)

    assert (code, error_line(output)) == (2, "error: every change to a connection needs a reason: give one.")


@pytest.mark.usefixtures("package")
def test_set_at_a_version_no_longer_in_force_is_refused(fcon: Fcon):
    fcon("connections", "set", "erp-prices", "base_address", TEST_ADDRESS, "--reason", REASON)

    code, output = fcon(
        "connections", "set", "erp-prices", "base_address", CODE_ADDRESS, "--reason", REASON, "--version", "0"
    )

    assert code == 2
    assert "someone else since it was read" in error_line(output)


@pytest.mark.usefixtures("package")
def test_clear_says_what_it_cleared_and_the_version_now(fcon: Fcon):
    fcon("connections", "set", "erp-prices", "base_address", TEST_ADDRESS, "--reason", REASON)

    code, output = fcon(
        "connections", "clear", "erp-prices", "base_address", "--reason", "the trial is over", "--version", "1"
    )

    assert (code, output.splitlines()[0]) == (0, "cleared the base_address of erp-prices, now at version 2.")


# -- set-secret ---------------------------------------------------------------------


@pytest.mark.usefixtures("package")
def test_set_secret_reads_the_value_from_standard_input_and_says_only_what_it_set(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    code, output = set_secret(fcon, monkeypatch, ACCEPTED)

    assert (code, output.splitlines()[0]) == (0, "set the secret erp-api-key of erp-prices.")
    assert ACCEPTED not in output


@pytest.mark.usefixtures("package")
def test_set_secret_without_the_key_is_refused(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("FCON_ENCRYPTION_KEY")

    code, output = set_secret(fcon, monkeypatch, ACCEPTED)

    assert code == 2
    assert "FCON_ENCRYPTION_KEY" in error_line(output)


@pytest.mark.usefixtures("package")
def test_set_secret_with_no_value_is_refused(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    code, output = set_secret(fcon, monkeypatch, "")

    assert (code, output) == (2, problems.no_secret_value().text() + "\n")


class Terminal(io.StringIO):
    """A terminal's input: what is typed there is asked for without echo."""

    def isatty(self) -> bool:
        return True


def test_on_a_terminal_the_secret_is_asked_for_without_echo():
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return ACCEPTED

    assert (read_secret(Terminal(), "erp-api-key", ask), asked) == (ACCEPTED, ["Value of erp-api-key: "])


def test_off_a_terminal_the_secret_is_the_first_line_of_standard_input():
    assert read_secret(io.StringIO(ACCEPTED + "\r\nthe rest\n"), "erp-api-key") == ACCEPTED


def test_a_secret_with_no_value_is_a_problem():
    with pytest.raises(ProblemError) as raised:
        read_secret(io.StringIO(""), "erp-api-key")

    assert raised.value.problem == problems.no_secret_value()


# -- test ------------------------------------------------------------------------------


def test_a_test_that_works_says_ok(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    ready(fcon, monkeypatch, ACCEPTED)

    code, output = fcon("connections", "test", "erp-prices", "--package", str(package))

    assert code == 0
    assert "ok: erp-prices" in output.splitlines()


def test_a_test_that_fails_says_why_and_exits_with_1(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    ready(fcon, monkeypatch, REFUSED)

    code, output = fcon("connections", "test", "erp-prices", "--package", str(package))

    assert code == 1
    assert "failed: erp-prices: the ERP refused the key ****" in output.splitlines()
    assert REFUSED not in output


def test_a_test_logs_its_outcome(package: Path, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    set_secret(fcon, monkeypatch, REFUSED)

    _, output = fcon("connections", "test", "erp-prices", "--package", str(package))

    assert "tested erp-prices: failed" in output


def test_a_connection_whose_connectors_have_no_test_is_a_problem(package: Path, fcon: Fcon):
    code, output = fcon("connections", "test", "erp-untested", "--package", str(package))

    assert code == 2
    assert error_line(output) == (
        "error: no connector of the package that uses erp-untested has a test:"
        " give its source or destination a test method."
    )


def test_a_package_whose_code_is_not_the_recorded_version_is_a_problem(package: Path, fcon: Fcon):
    (package / "src" / "shop_flows" / "flows.py").write_text(
        FLOWS.replace("notes", "other") % {"address": CODE_ADDRESS, "accepted": ACCEPTED, "connection": "pass"},
        encoding="utf-8",
    )

    code, output = fcon("connections", "test", "erp-prices", "--package", str(package))

    assert (code, output) == (2, problems.code_differs("shop-flows", "1.0").text() + "\n")
