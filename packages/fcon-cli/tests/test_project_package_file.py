"""Tests of `fcon build` writing the package file: the wheel, the lock and the manifest in `dist/<package>-<version>.fcon` (#65; spec: project-commands; design decisions 1 and 2).

`uv lock` needs a package index, so every test gives the command a runner that answers
`uv lock` and `uv export` as uv would, with a lock written here; one test runs the real
`uv build`, the others answer it with a small wheel. `--bundle` downloads the libraries' wheels
from a server on 127.0.0.1 that each test starts.
"""

import hashlib
import json
import subprocess
import threading
import zipfile
from collections.abc import Callable, Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from fcon_cli.project.build import build
from fcon_sdk.package_file import read_lock, read_manifest

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)
type Runner = Callable[..., subprocess.CompletedProcess[str]]

# The product's own packages and what only they need are left out: a worker's host has them already.
# Never in colour: with FORCE_COLOR set, uv colours the lock's comment lines, which is not TOML.
EXPORT = [
    "export",
    "--color",
    "never",
    "--format",
    "pylock.toml",
    "--no-dev",
    "--no-emit-project",
    "--frozen",
    "--prune",
    "fcon-sdk",
    "--prune",
    "fcon-cli",
]
HEADER = 'lock-version = "1.0"\ncreated-by = "uv"\nrequires-python = ">=3.14"\n'


def locked(name: str, version: str, wheels: dict[str, bytes], address: str | None = None) -> str:
    """The lock's table of a library whose wheels are `wheels`, by file name, served at `address` when given."""
    lines: list[str] = []
    for filename, content in wheels.items():
        url = f'url = "{address}/{filename}", ' if address else f'name = "{filename}", '
        sha256 = hashlib.sha256(content).hexdigest()
        lines.append(f'    {{ {url}size = {len(content)}, hashes = {{ sha256 = "{sha256}" }} }},')
    return f'\n[[packages]]\nname = "{name}"\nversion = "{version}"\nwheels = [\n' + "\n".join(lines) + "\n]\n"


TIDY_DATES = {"tidy_dates-2.1-py3-none-any.whl": b"the tidy-dates wheel"}
COLUMNAR = {
    "columnar-26.0.1-cp314-cp314-manylinux_2_28_x86_64.whl": b"columnar for x86-64",
    "columnar-26.0.1-cp314-cp314-manylinux_2_28_aarch64.whl": b"columnar for ARM",
    "columnar-26.0.1-cp314-cp314-win_amd64.whl": b"columnar for Windows",
}


def uv_answering(lock: str, *, real_build: bool = False, seen: list[list[str]] | None = None) -> Runner:
    """A runner that answers `uv lock` and `uv export` with `lock`, and `uv build` with a small wheel or the real one."""

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if seen is not None:
            seen.append(command[1:])
        if command[1] == "build" and real_build:
            return subprocess.run(command, check=False, text=True, capture_output=True, cwd=options["cwd"])
        if command[1] == "build":
            out = Path(command[command.index("--out-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / "shop_flows-0.1.0-py3-none-any.whl").write_bytes(b"the shop-flows wheel")
        return subprocess.CompletedProcess(command, 0, lock if command[1] == "export" else "", "")

    return run


def test_the_build_writes_the_wheel_the_catalog_and_the_package_file(project: Path) -> None:
    report = build(project, runner=uv_answering(HEADER + locked("tidy-dates", "2.1", TIDY_DATES), real_build=True))
    assert report.ok, report.findings
    assert report.data["files"] == [
        "dist/shop_flows-0.1.0-py3-none-any.whl",
        "dist/shop-flows-0.1.0.catalog.json",
        "dist/shop-flows-0.1.0.fcon",
    ]
    catalog = json.loads((project / "dist/shop-flows-0.1.0.catalog.json").read_text(encoding="utf-8"))
    assert [flow["name"] for flow in catalog["flows"]] == ["shop-flows.orders-sync"]


def test_the_package_file_carries_the_manifest_the_lock_and_the_wheel(project: Path) -> None:
    lock = HEADER + locked("tidy-dates", "2.1", TIDY_DATES)
    build(project, runner=uv_answering(lock))
    with zipfile.ZipFile(project / "dist/shop-flows-0.1.0.fcon") as archive:
        manifest = read_manifest(archive)
        assert [each.name for each in read_lock(archive)] == ["tidy-dates"]
        assert archive.read(manifest.wheel) == b"the shop-flows wheel"
    assert (manifest.package, manifest.version, manifest.contract, manifest.bundled) == (
        "shop-flows",
        "0.1.0",
        1,
        False,
    )
    assert manifest.summary == "Flows and connectors for Feather Connect."
    assert manifest.wheel == "shop_flows-0.1.0-py3-none-any.whl"
    catalog = json.loads((project / "dist/shop-flows-0.1.0.catalog.json").read_text(encoding="utf-8"))
    assert manifest.catalog == catalog


def test_the_checksum_is_reported_with_the_package_file(project: Path) -> None:
    report = build(project, runner=uv_answering(HEADER))
    checksum = hashlib.sha256((project / "dist/shop-flows-0.1.0.fcon").read_bytes()).hexdigest()
    assert (report.data["package_file"], report.data["checksum"]) == ("dist/shop-flows-0.1.0.fcon", checksum)
    assert report.closing is not None and report.closing.startswith(f"built shop-flows 0.1.0, checksum {checksum}: ")


def test_the_lock_is_made_then_exported_without_the_project_or_its_development_tools(project: Path) -> None:
    seen: list[list[str]] = []
    build(project, runner=uv_answering(HEADER, seen=seen))
    assert seen[1:] == [["lock"], EXPORT]


def test_a_library_with_no_arm_build_is_named_and_nothing_is_built(project: Path) -> None:
    only_x86 = {"columnar-26.0.1-cp314-cp314-manylinux_2_28_x86_64.whl": b"columnar for x86-64"}
    report = build(project, runner=uv_answering(HEADER + locked("columnar", "26.0.1", only_x86)))
    [finding] = report.findings
    assert (finding.code, finding.where) == ("lock-refused", "pylock.toml")
    assert (
        finding.message == "the library columnar 26.0.1 has no ready-made build for Linux on ARM processors (aarch64)"
    )
    assert finding.fix == "Choose a version of columnar that has one, or another library, then build again."
    assert (report.closing, report.data) == ("nothing was built.", {"files": []})
    assert not (project / "dist").exists()


def test_a_lock_uv_cannot_make_names_uvs_last_lines(project: Path) -> None:
    def no_index(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if command[1] == "lock":
            return subprocess.CompletedProcess(command, 1, "", "error: no index answered for tidy-dates\n")
        return uv_answering(HEADER)(command, **options)

    [finding] = build(project, runner=no_index).findings
    assert (finding.code, finding.where) == ("lock-failed", "pyproject.toml")
    assert finding.message == "uv could not lock the package's libraries: error: no index answered for tidy-dates"
    assert not (project / "dist").exists()


def test_a_project_with_no_description_builds_nothing(project: Path) -> None:
    pyproject = project / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(text.replace('description = "Flows and connectors for Feather Connect."\n', ""), "utf-8")
    [finding] = build(project, runner=uv_answering(HEADER)).findings
    assert (finding.code, finding.where) == ("package-file-refused", "pyproject.toml")
    assert finding.message == "pyproject.toml gives no description, which the package file carries as its summary"
    assert not (project / "dist").exists()


def test_a_pyproject_saved_with_a_byte_order_mark_gives_the_summary(project: Path) -> None:
    pyproject = project / "pyproject.toml"
    pyproject.write_text(pyproject.read_text(encoding="utf-8"), encoding="utf-8-sig")
    report = build(project, runner=uv_answering(HEADER))
    assert report.ok, report.findings
    with zipfile.ZipFile(project / "dist/shop-flows-0.1.0.fcon") as archive:
        assert read_manifest(archive).summary == "Flows and connectors for Feather Connect."


def test_a_catalog_too_large_for_the_manifest_builds_nothing(project: Path) -> None:
    pyproject = project / "pyproject.toml"
    text = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(text.replace("Flows and connectors", "x" * 1_000_000), encoding="utf-8")
    [finding] = build(project, runner=uv_answering(HEADER)).findings
    assert (finding.code, finding.where) == ("package-file-refused", "dist/shop-flows-0.1.0.fcon")
    assert finding.message == "manifest.json is larger than 1,000,000 bytes"
    assert not (project / "dist").exists()


def test_an_old_wheel_in_dist_is_not_taken_for_the_new_one(project: Path) -> None:
    (project / "dist").mkdir()
    (project / "dist/shop_flows-0.1.0-cp314-cp314-manylinux_2_28_x86_64.whl").write_bytes(b"an old build")
    report = build(project, runner=uv_answering(HEADER))
    with zipfile.ZipFile(project / "dist/shop-flows-0.1.0.fcon") as archive:
        assert read_manifest(archive).wheel == "shop_flows-0.1.0-py3-none-any.whl"
    assert cast(list[str], report.data["files"])[0] == "dist/shop_flows-0.1.0-py3-none-any.whl"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def index(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A server of the files in a folder, on 127.0.0.1: its address and the folder."""
    folder = tmp_path / "wheels"
    folder.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(folder)))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", folder
    server.shutdown()
    thread.join()
    server.server_close()


def serving(folder: Path, wheels: dict[str, bytes]) -> None:
    for filename, content in wheels.items():
        (folder / filename).write_bytes(content)


def test_the_libraries_travel_in_the_file(project: Path, index: tuple[str, Path]) -> None:
    address, folder = index
    serving(folder, TIDY_DATES | COLUMNAR)
    lock = HEADER + locked("tidy-dates", "2.1", TIDY_DATES, address) + locked("columnar", "26.0.1", COLUMNAR, address)
    report = build(project, runner=uv_answering(lock), bundle=True)
    assert report.ok, report.findings
    with zipfile.ZipFile(project / "dist/shop-flows-0.1.0.fcon") as archive:
        assert read_manifest(archive).bundled is True
        carried = {name: archive.read(name) for name in archive.namelist() if name.startswith("libraries/")}
    assert carried == {
        "libraries/tidy_dates-2.1-py3-none-any.whl": b"the tidy-dates wheel",
        "libraries/columnar-26.0.1-cp314-cp314-manylinux_2_28_x86_64.whl": b"columnar for x86-64",
        "libraries/columnar-26.0.1-cp314-cp314-manylinux_2_28_aarch64.whl": b"columnar for ARM",
    }


def test_a_library_whose_download_differs_from_the_lock_is_named(project: Path, index: tuple[str, Path]) -> None:
    address, folder = index
    serving(folder, {"tidy_dates-2.1-py3-none-any.whl": b"another tidy-dates"})
    report = build(project, runner=uv_answering(HEADER + locked("tidy-dates", "2.1", TIDY_DATES, address)), bundle=True)
    [finding] = report.findings
    assert (finding.code, finding.where) == ("bundle-failed", "library tidy-dates")
    assert finding.message == (
        "the wheel tidy_dates-2.1-py3-none-any.whl of the library tidy-dates downloaded from 127.0.0.1 "
        "does not match the lock's hash"
    )
    assert not (project / "dist").exists()


def test_a_library_with_no_address_cannot_be_bundled(project: Path) -> None:
    report = build(project, runner=uv_answering(HEADER + locked("tidy-dates", "2.1", TIDY_DATES)), bundle=True)
    [finding] = report.findings
    assert (finding.code, finding.where) == ("bundle-failed", "library tidy-dates")
    assert (
        finding.message
        == "the lock gives no address for the wheel tidy_dates-2.1-py3-none-any.whl, so it can't be bundled"
    )


def test_a_library_the_server_does_not_have_is_named(project: Path, index: tuple[str, Path]) -> None:
    address, _ = index
    report = build(project, runner=uv_answering(HEADER + locked("tidy-dates", "2.1", TIDY_DATES, address)), bundle=True)
    [finding] = report.findings
    assert finding.message == (
        "the wheel tidy_dates-2.1-py3-none-any.whl of the library tidy-dates could not be downloaded "
        "from 127.0.0.1: it answered 404"
    )


def test_the_bundle_option_is_taken_on_the_command_line(project: Path, fcon: Fcon) -> None:
    (project / "fcon.toml").write_text("", encoding="utf-8")
    code, output = fcon("build", "--bundle")
    assert code == 1 and "nothing was built: the check fails." in output
