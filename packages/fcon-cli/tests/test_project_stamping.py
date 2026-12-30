"""The stamped copy of a project `fcon dev` builds (dev-loop, design decision 2): a version of its own, the project untouched."""

import shutil
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from fcon_cli.project import stamping
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.project.layout import load
from fcon_cli.project.stamping import stamped, stamped_copy
from fcon_server.registry.version_order import is_older

NOW = datetime(2026, 12, 30, 14, 15, 0, tzinfo=UTC)


def copied(project: Path, tmp_path: Path) -> tuple[Path, str]:
    return stamped_copy(load(project, Report("dev")), tmp_path / "scratch", NOW)


def pyproject(folder: Path) -> dict[str, Any]:
    return tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0", "0.1.0.post20261230141500"),
        ("1.4rc1", "1.4rc1.post20261230141500"),
        ("1.3.post2", "1.3.post20261230141500"),
        ("1.3.dev4", "1.3.post20261230141500"),
    ],
)
def test_a_try_has_a_version_newer_than_the_projects(version: str, expected: str):
    assert stamped(version, NOW) == expected
    assert is_older(version, expected)


def test_the_copy_has_the_stamped_version_and_the_project_keeps_its_own(project: Path, tmp_path: Path):
    before = (project / "pyproject.toml").read_bytes()

    copy, version = copied(project, tmp_path)

    assert (version, pyproject(copy)["project"]["version"]) == ("0.1.0.post20261230141500",) * 2
    assert (project / "pyproject.toml").read_bytes() == before
    assert (copy / "src" / "shop_flows" / "orders_sync.py").is_file()


def test_what_is_the_developers_own_or_data_stays_out_of_the_copy(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(stamping, "LARGEST_LOOSE", 5000)
    for name in (".env", "fcon.local.toml", "warehouse.duckdb", "src/kept.csv"):
        (project / name).write_text("x", encoding="utf-8")
    (project / "orders.csv").write_text("x" * 5001, encoding="utf-8")
    (project / "src/kept.csv").write_text("x" * 5001, encoding="utf-8")
    for folder in (".git", ".venv", "dist"):
        (project / folder).mkdir(exist_ok=True)

    copy, _ = copied(project, tmp_path)

    there = {each.name for each in copy.iterdir()}
    assert there.isdisjoint({".env", "fcon.local.toml", "warehouse.duckdb", "orders.csv", ".git", ".venv", "dist"})
    assert (copy / "src/kept.csv").is_file()


def test_a_folder_of_code_named_build_is_copied(project: Path, tmp_path: Path):
    (project / "src/shop_flows/build").mkdir()
    (project / "src/shop_flows/build/orders.py").write_text("", encoding="utf-8")

    copy, _ = copied(project, tmp_path)

    assert (copy / "src/shop_flows/build/orders.py").is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="making a symbolic link needs a right there")
def test_an_editors_lock_file_does_not_stop_a_try(project: Path, tmp_path: Path):
    (project / "src/.#orders.py").symlink_to("nobody@nowhere")

    copied(project, tmp_path)


@pytest.mark.parametrize("source", ["{ workspace = true }", "[{ workspace = true, marker = \"os_name == 'nt'\" }]"])
def test_a_library_of_the_projects_workspace_is_refused(project: Path, tmp_path: Path, source: str):
    path = project / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[tool.uv.sources]\n", f"[tool.uv.sources]\nlib = {source}\n"), "utf-8")

    with pytest.raises(UsedWronglyError, match="lib comes from the project's uv workspace"):
        copied(project, tmp_path)


def test_a_path_out_of_the_project_is_still_found_from_the_copy(project: Path, tmp_path: Path):
    path = project / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    shared = '[tool.uv.sources]\nshared = { path = "../shared" }\nown = { path = "libs/own" }\n'
    path.write_text(text.replace("[tool.uv.sources]\n", shared), encoding="utf-8")

    copy, _ = copied(project, tmp_path)

    sources = pyproject(copy)["tool"]["uv"]["sources"]
    assert sources["shared"] == {"path": (project.parent / "shared").as_posix()}
    assert sources["own"] == {"path": "libs/own"}


@pytest.mark.parametrize(
    "written",
    [
        'project = { name = "shop-flows", version = "0.1.0" }\n',
        '[project]\nname = "shop-flows"\nversion = """0.1.0"""\n',
    ],
)
def test_a_version_that_cannot_be_replaced_is_refused(project: Path, tmp_path: Path, written: str):
    (project / "pyproject.toml").write_text(written, encoding="utf-8")

    with pytest.raises(UsedWronglyError) as refused:
        copied(project, tmp_path)

    assert refused.value.finding.code == "not-stamped"


def test_a_file_that_cannot_be_copied_is_said(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def refusing(*_: object, **__: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(shutil, "copytree", refusing)

    with pytest.raises(UsedWronglyError, match="in use"):
        copied(project, tmp_path)
