"""Whether a package folder's code is the version the catalog recorded (running-work, "Only matching code is hosted").

The worker reads the code's definitions in a process of its own, with a host's environment, so
package code never runs beside the database address (ADR 0031), and compares their checksum with
the one the catalog recorded.
"""

import json
import secrets
import sys
from pathlib import Path

import pytest

from fcon_sdk import import_declarations
from fcon_sdk.catalog import catalog_definitions
from fcon_server.catalog.definitions import read_definitions
from fcon_server.hosting.process import HostSetup
from fcon_server.store.context import Context
from fcon_server.store.tables import PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.worker import code, describe
from fcon_server.worker.code import CodeDiffersError, CodeNotReadError, check_code, code_checksum
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.load_check import Crashed, load_check

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


def write_package(folder: Path, code: str = DATASETS) -> tuple[Path, str]:
    """A package of a name of its own under `folder`: its `src` folder and its module's name."""
    module = f"orders_{secrets.token_hex(3)}"
    source = folder / "src"
    (source / module).mkdir(parents=True)
    (source / module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (source / module / "datasets.py").write_text(code, encoding="utf-8")
    return source, module


def checksum_in_this_process(source: Path, module: str) -> str:
    """The checksum `fcon catalog record` gives the definitions the flow library writes for the package."""
    sys.path.insert(0, str(source))
    try:
        definitions = catalog_definitions(import_declarations(module), package="orders", version="1.0")
    finally:
        sys.path.remove(str(source))
        for name in [each for each in sys.modules if each.startswith(module)]:
            del sys.modules[name]
    return read_definitions(definitions).checksum


def test_the_codes_checksum_is_the_one_recording_its_definitions_gives(tmp_path: Path):
    source, module = write_package(tmp_path)

    found = code_checksum(source, module, package="orders", version="1.0")

    assert found == checksum_in_this_process(source, module)


def test_code_that_cannot_be_imported_is_refused_with_its_error(tmp_path: Path):
    source, module = write_package(tmp_path, "import no_such_library")

    with pytest.raises(CodeNotReadError, match="no_such_library"):
        code_checksum(source, module, package="orders", version="1.0")


def recorded(store: Store, context: Context, checksum: str) -> None:
    """The package orders 1.0, recorded in the tenant's catalog with that checksum."""
    with store.transaction(context) as tx:
        tx.insert(PACKAGE_VERSION, {"package": "orders", "version": "1.0", "checksum": checksum})


@pytest.mark.database
def test_code_other_than_the_recorded_versions_is_refused(store: Store, tenant: Context, tmp_path: Path):
    source, module = write_package(tmp_path)
    recorded(store, tenant, "0" * 64)

    with pytest.raises(CodeDiffersError):
        check_code(store, tenant, source, module, Hosted("orders", "1.0"))


def test_describe_prints_the_definitions_the_flow_library_writes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    source, module = write_package(tmp_path)
    expected = checksum_in_this_process(source, module)
    sys.path.insert(0, str(source))
    try:
        describe.main([module, "orders", "1.0"])
    finally:
        sys.path.remove(str(source))
        for name in [each for each in sys.modules if each.startswith(module)]:
            del sys.modules[name]

    assert read_definitions(json.loads(capsys.readouterr().out)).checksum == expected


def test_the_code_is_read_as_the_workers_hosts_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """On a production worker a folder's code is read as a pool user with a host's limits, never as the worker."""
    source, module = write_package(tmp_path)
    isolated = HostSetup(mode="isolated")
    seen: list[HostSetup] = []

    def spy(  # load_check's own parameters
        site: Path, module: str, package: str, version: str, *, time_limit_s: float, setup: HostSetup
    ) -> bytes | Crashed:
        seen.append(setup)
        return load_check(site, module, package, version, time_limit_s=time_limit_s)

    monkeypatch.setattr(code, "load_check", spy)

    found = code_checksum(source, module, package="orders", version="1.0", setup=isolated)

    assert (found, seen) == (checksum_in_this_process(source, module), [isolated])


def crashed(*_: object, **__: object) -> Crashed:
    """A load check whose process was killed."""
    return Crashed("killed by a signal")


def test_code_whose_check_crashes_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source, module = write_package(tmp_path)
    monkeypatch.setattr(code, "load_check", crashed)

    with pytest.raises(CodeNotReadError, match="killed by a signal"):
        code_checksum(source, module, package="orders", version="1.0")


def test_a_relative_folder_is_read_from_where_the_worker_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`fcon worker --package ./shop-flows`: the load check runs in a folder of its own, so the path is made absolute."""
    _, module = write_package(tmp_path)
    monkeypatch.chdir(tmp_path)

    found = code_checksum(Path("src"), module, package="orders", version="1.0")

    assert found == checksum_in_this_process(tmp_path / "src", module)
