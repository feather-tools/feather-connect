"""Tests of `scripts/product_index.py`: the product's wheels served as a local package index (#125, design 4).

No test builds a wheel: the command runner is passed in and, for each package, writes a wheel that holds
only its name and version. The servers are made on a free port of 127.0.0.1. One test has uv itself lock a
project from the index; it needs no other index, so no network.
"""

import os
import subprocess
import threading
import tomllib
import urllib.request
import zipfile
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest

import product_index
from fcon_sdk.package_file import parse_lock, sha256_of


def workspace(root: Path, *connectors: str) -> Path:
    """A checkout holding a pyproject.toml for each named connector package under packages/connectors/."""
    for name in connectors:
        folder = root / "packages" / "connectors" / name
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n', encoding="utf-8")
    return root


def write_wheel(folder: Path, name: str, needs: str = "") -> Path:
    """A wheel of the package `name` at 0.1.0rc1, with nothing in it but what uv reads of it."""
    module = name.replace("-", "_")
    path = folder / f"{module}-0.1.0rc1-py3-none-any.whl"
    about = f"{module}-0.1.0rc1.dist-info"
    with zipfile.ZipFile(path, "w") as wheel:
        needed = f"Requires-Dist: {needs}\n" if needs else ""
        wheel.writestr(f"{about}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1.0rc1\n{needed}")
        wheel.writestr(f"{about}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"{about}/RECORD", "")
    return path


@contextmanager
def serving(folder: Path) -> Generator[str]:
    """The folder served as the index is: its address."""
    with product_index.make_server(folder, 0) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            thread.join()


class Runner:
    """Stands in for subprocess.run: keeps each command, fails the one named `fails`, else writes its wheel."""

    def __init__(self, fails: str | None = None):
        self.commands: list[list[str]] = []
        self.fails = fails

    def __call__(self, command: Sequence[str], *, cwd: Path, check: bool) -> object:
        self.commands.append(list(command))
        if self.fails in command:
            raise subprocess.CalledProcessError(1, command)
        write_wheel(Path(command[-1]), command[3])
        return None


def test_the_packages_are_the_three_products_then_each_connector_found(tmp_path: Path):
    root = workspace(tmp_path, "fcon-connector-b", "fcon-connector-a")

    assert product_index.product_packages(root) == [
        "fcon-sdk",
        "fcon-cli",
        "fcon-server",
        "fcon-connector-a",
        "fcon-connector-b",
    ]


def test_each_package_is_built_as_a_wheel_into_the_folder(tmp_path: Path):
    runner = Runner()

    product_index.build_wheels(tmp_path, ["fcon-sdk", "fcon-cli"], tmp_path / "out", runner)

    assert runner.commands == [
        ["uv", "build", "--package", "fcon-sdk", "--wheel", "-o", str(tmp_path / "out")],
        ["uv", "build", "--package", "fcon-cli", "--wheel", "-o", str(tmp_path / "out")],
    ]


def test_old_wheels_of_the_packages_built_are_cleared_before_a_build(tmp_path: Path):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "fcon_sdk-0.0.1-py3-none-any.whl").write_bytes(b"old")
    (folder / "fcon_connector_a-0.0.1-py3-none-any.whl").write_bytes(b"old")

    product_index.build_wheels(tmp_path, ["fcon-sdk", "fcon-connector-a"], folder, Runner())

    assert sorted(path.name for path in folder.iterdir()) == [
        "fcon_connector_a-0.1.0rc1-py3-none-any.whl",
        "fcon_sdk-0.1.0rc1-py3-none-any.whl",
    ]


def test_other_files_in_the_folder_are_kept(tmp_path: Path):
    folder = tmp_path / "out"
    folder.mkdir()
    kept = ["fcon_sdk_extra-1.0-py3-none-any.whl", "requests-2.0-py3-none-any.whl", "notes.txt"]
    for name in kept:
        (folder / name).write_bytes(b"mine")

    product_index.build_wheels(tmp_path, ["fcon-sdk"], folder, Runner())

    assert sorted(path.name for path in folder.iterdir()) == sorted([*kept, "fcon_sdk-0.1.0rc1-py3-none-any.whl"])


def test_the_server_is_on_127_0_0_1_and_has_each_page_asked_for_again(tmp_path: Path):
    product_index.write_index(write_wheel(tmp_path, "fcon-sdk").parent, tmp_path / "site")

    with serving(tmp_path / "site") as address, urllib.request.urlopen(f"{address}/simple/fcon-sdk/") as answer:  # noqa: S310  # this test's own server
        page, kept_for = answer.read().decode(), answer.headers["Cache-Control"]

    assert (
        f"fcon_sdk-0.1.0rc1-py3-none-any.whl#sha256={sha256_of(tmp_path / 'fcon_sdk-0.1.0rc1-py3-none-any.whl')}"
        in page
    )
    assert kept_for == "no-cache"  # a wheel built again has the same version and another checksum


PROJECT = """
[project]
name = "my-flows"
version = "0.1.0"
requires-python = ">=3.14"
dependencies = ["fcon-sdk", "fcon-connector-a"]

[[tool.uv.index]]
name = "feather-connect"
url = "http://127.0.0.1:9/simple/"
explicit = true

[tool.uv.sources]
fcon-sdk = { index = "feather-connect" }
fcon-connector-a = { index = "feather-connect" }
"""  # the index it names, as the published one before the first release, gives nothing


def test_a_project_locks_from_it_by_uv_index_alone_with_the_checksums_a_build_needs(tmp_path: Path):
    wheels, project = tmp_path / "wheels", tmp_path / "my-flows"
    wheels.mkdir()
    project.mkdir()
    write_wheel(wheels, "fcon-sdk")
    connector = write_wheel(wheels, "fcon-connector-a", needs="fcon-sdk>=0.1.0rc1")
    product_index.write_index(wheels, wheels / "site")
    (project / "pyproject.toml").write_text(PROJECT, encoding="utf-8")

    with serving(wheels / "site") as address:
        found = f"{product_index.INDEX_NAME}={address}/simple/"
        env = os.environ | {"UV_INDEX": found, "UV_CACHE_DIR": str(tmp_path / "cache")}
        for command in (
            ["uv", "lock"],
            ["uv", "export", "-q", "--frozen", "--format", "pylock.toml", "-o", "pylock.toml"],
        ):
            subprocess.run(command, cwd=project, env=env, check=True)

    [locked] = parse_lock((project / "pylock.toml").read_text(encoding="utf-8"))
    assert (locked.name, [wheel.sha256 for wheel in locked.wheels]) == ("fcon-connector-a", [sha256_of(connector)])


def test_every_new_project_calls_the_published_index_by_the_name_uv_index_takes():
    packages = product_index.ROOT / "packages"
    files = [
        *packages.glob("templates/*/src/*/project/pyproject.toml"),
        *packages.glob("fcon-cli/src/*/project/skeleton/pyproject.toml.tmpl"),
    ]

    assert {file.name for file in files} >= {"pyproject.toml", "pyproject.toml.tmpl"}
    for file in files:
        assert [each["name"] for each in tomllib.loads(file.read_text("utf-8"))["tool"]["uv"]["index"]] == [
            product_index.INDEX_NAME
        ]


def run_main(root: Path, *argv: str, runner: Runner | None = None) -> int:
    """Runs main with a recording runner and a wait that stops at once, as Ctrl+C would."""

    def wait(server: object) -> None:
        raise KeyboardInterrupt

    return product_index.main(["--port", "0", *argv], root=root, run=runner or Runner(), wait=wait)


def test_main_serves_the_built_folder_and_says_how_to_stop(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    runner = Runner()

    code = run_main(workspace(tmp_path, "fcon-connector-a"), runner=runner)

    out = capsys.readouterr().out
    assert code == 0
    assert runner.commands[-1][3] == "fcon-connector-a"
    assert str(tmp_path / "dist" / "product-index") in runner.commands[0]
    assert "UV_INDEX is feather-connect=http://127.0.0.1:" in out
    assert "Ctrl+C" in out


def test_the_build_never_asks_the_index_it_is_making(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("UV_INDEX", "feather-connect=http://127.0.0.1:8140/simple/")

    run_main(tmp_path)

    assert "UV_INDEX" not in os.environ


def test_main_builds_into_the_folder_given(tmp_path: Path):
    runner = Runner()

    run_main(tmp_path, "--folder", str(tmp_path / "elsewhere"), runner=runner)

    assert runner.commands[0][-1] == str(tmp_path / "elsewhere")


def test_a_relative_folder_is_taken_from_where_the_command_is_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    runner = Runner()

    run_main(tmp_path / "checkout", "--folder", "wheels", runner=runner)

    assert runner.commands[0][-1] == str(caller / "wheels")


def test_a_failed_build_is_reported_and_nothing_is_served(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    code = run_main(tmp_path, runner=Runner(fails="fcon-cli"))

    err = capsys.readouterr().err
    assert code == 2
    assert "could not build fcon-cli" in err


def test_a_port_in_use_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    taken = product_index.make_server(tmp_path, 0)
    try:
        port = taken.server_address[1]
        code = product_index.main(["--port", str(port)], root=tmp_path, run=Runner(), wait=lambda server: None)
    finally:
        taken.server_close()

    err = capsys.readouterr().err
    assert code == 2
    assert f"cannot serve on 127.0.0.1:{port}" in err
