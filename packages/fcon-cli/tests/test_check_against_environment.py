"""Tests of `fcon check --env <name>`: the offline check, then what only the environment knows (server-commands, decision 6).

The command line sends the project's catalog and the names of the settings `fcon.toml` gives
values; the server's findings (`setting-without-value`) join the offline ones in
one report. With an environment, a setting with no value is the environment's to judge, so the
offline warning for it gives way. Each test's project is a package of its own, as the server's
tenant `default` is shared by the session's tests.
"""

import json
import secrets
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import pytest

from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY, OPERATOR_SETTING, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-check-env")
type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]

FLOWS = '''"""Flows of the test: the orders' source needs a region."""
import fcon_sdk as fc
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination


class ShopSettings(fc.Settings):
    region: str


class Shop(FetchingMemorySource):
    settings = ShopSettings


orders = fc.Dataset("orders", source=Shop(key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-sync", orders, to=[MemoryDestination("crm")])
'''


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon) -> str:
    """A new project of a package of its own, its orders' source needing a region; the current folder. Its name."""
    name = f"shop-{secrets.token_hex(3)}"
    folder = tmp_path / name
    folder.mkdir()
    monkeypatch.chdir(folder)
    code, output = fcon("new", "flow", "orders-sync", "--package", name)
    assert code == 0, output
    (folder / "src" / name.replace("-", "_") / "orders_sync.py").write_text(FLOWS, encoding="utf-8")
    return name


@pytest.fixture
def staging(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment "staging", and an operator's token for it."""
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(Role.OPERATOR))


def declared(store: Store, package: str, name: str) -> UUID:
    """Puts the dataset `name` of `package` in staging's catalog; gives its entry's id."""
    with store.transaction(DEFAULT) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
        entry = tx.insert(
            CATALOG_ENTRY,
            {
                "kind": "dataset",
                "name": name,
                "package": package,
                "package_version_id": version["id"],
                "is_in_code": True,
            },
        )
    assert isinstance(entry["id"], UUID)
    return entry["id"]


def findings(output: str) -> list[tuple[str, str, str]]:
    return [(each["level"], each["code"], each["message"]) for each in json.loads(output)["findings"]]


@pytest.mark.usefixtures("staging")
def test_a_setting_with_no_value_on_the_environment_fails_the_check(fcon: Fcon, package: str):
    code, output = fcon("check", "--env", "staging", "--json")

    assert (code, findings(output)) == (1, [("error", "setting-without-value", "region has no value on staging")])


@pytest.mark.usefixtures("staging")
def test_a_value_an_operator_set_on_the_environment_passes(fcon: Fcon, package: str, store: Store):
    entry = declared(store, package, f"{package}.orders")
    with store.transaction(DEFAULT) as tx:
        tx.insert(OPERATOR_SETTING, {"entry_id": entry, "setting": "region", "value": "eu"})

    code, output = fcon("check", "--env", "staging")

    assert (code, output.splitlines()[-1]) == (0, "the check passes.")


@pytest.mark.usefixtures("staging")
def test_a_value_in_the_project_passes(fcon: Fcon, package: str):
    with Path("fcon.toml").open("a", encoding="utf-8") as file:
        file.write('\n[settings.orders]\nregion = "eu"\n')

    assert fcon("check", "--env", "staging")[0] == 0


@pytest.mark.usefixtures("staging")
def test_the_answer_names_the_environment_checked(fcon: Fcon, package: str):
    assert json.loads(fcon("check", "--env", "staging", "--json")[1])["environment"] == "staging"


def test_without_an_environment_a_setting_with_no_value_stays_a_warning(fcon: Fcon, package: str):
    assert findings(fcon("check", "--json")[1]) == [("warning", "setting-without-value", "region has no value")]


def test_an_environment_with_no_address_stops_the_check(fcon: Fcon, package: str):
    code, output = fcon("check", "--env", "staging", "--json")

    assert (code, [each[1] for each in findings(output)]) == (2, ["no-address"])


def test_a_server_out_of_reach_stops_the_check_keeping_what_it_found(
    fcon: Fcon, package: str, free_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FCON_ENV_STAGING_URL", f"http://127.0.0.1:{free_port}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_" + "x" * 43)

    code, output = fcon("check", "--env", "staging", "--json")

    assert (code, [each[1] for each in findings(output)]) == (2, ["setting-without-value", "cannot-reach"])


def test_a_package_that_cannot_be_imported_is_not_sent(
    fcon: Fcon, package: str, free_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FCON_ENV_STAGING_URL", f"http://127.0.0.1:{free_port}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_" + "x" * 43)
    (Path("src") / package.replace("-", "_") / "orders_sync.py").write_text("raise SystemError\n", encoding="utf-8")

    code, output = fcon("check", "--env", "staging", "--json")

    assert (code, "cannot-reach" in output) == (1, False)


def test_a_package_the_catalog_refuses_is_not_sent(
    fcon: Fcon, package: str, free_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FCON_ENV_STAGING_URL", f"http://127.0.0.1:{free_port}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_" + "x" * 43)
    with (Path("src") / package.replace("-", "_") / "orders_sync.py").open("a", encoding="utf-8") as file:
        file.write(
            "\nfrom fcon_sdk.testing import MemorySource\n"
            'kept = MemorySource(key="id")\n'
            'kept.deletes_note = fc.CheckNote("missing-records-kept", "a record missing is kept", "Give one=.")\n'
            'sales = fc.Dataset("sales", kept, key="id", change=fc.Full())\n'
        )

    code, output = fcon("check", "--env", "staging", "--json")

    assert (code, "full-deletes-unasked" in output, "cannot-reach" in output) == (1, True, False)
