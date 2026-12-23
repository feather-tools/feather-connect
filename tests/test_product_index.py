"""Tests of `scripts/product_index.py`: the product's wheels served as a local package index (#125, design 4).

No test builds a wheel: the command runner is passed in and records what it was asked to run.
The server is made on a free port of 127.0.0.1 and asked for its listing once.
"""

import subprocess
import threading
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import pytest

import product_index


def workspace(root: Path, *connectors: str) -> Path:
    """A checkout holding a pyproject.toml for each named connector package under packages/connectors/."""
    for name in connectors:
        folder = root / "packages" / "connectors" / name
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n', encoding="utf-8")
    return root


class Runner:
    """Stands in for subprocess.run: keeps each command, and fails the one named `fails`."""

    def __init__(self, fails: str | None = None):
        self.commands: list[list[str]] = []
        self.fails = fails

    def __call__(self, command: Sequence[str], *, cwd: Path, check: bool) -> object:
        self.commands.append(list(command))
        if self.fails in command:
            raise subprocess.CalledProcessError(1, command)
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

    assert list(folder.iterdir()) == []


def test_other_files_in_the_folder_are_kept(tmp_path: Path):
    folder = tmp_path / "out"
    folder.mkdir()
    kept = ["fcon_sdk_extra-1.0-py3-none-any.whl", "requests-2.0-py3-none-any.whl", "notes.txt"]
    for name in kept:
        (folder / name).write_bytes(b"mine")

    product_index.build_wheels(tmp_path, ["fcon-sdk"], folder, Runner())

    assert sorted(path.name for path in folder.iterdir()) == sorted(kept)


def test_the_server_lists_the_folders_wheels_on_127_0_0_1(tmp_path: Path):
    (tmp_path / "fcon_sdk-0.1.0-py3-none-any.whl").write_bytes(b"wheel")
    server = product_index.make_server(tmp_path, 0)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as answer:
            listing = answer.read().decode()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    assert host == "127.0.0.1"
    assert "fcon_sdk-0.1.0-py3-none-any.whl" in listing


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
    assert "http://127.0.0.1:" in out
    assert "Ctrl+C" in out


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
