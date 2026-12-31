"""Tests of `fcon new flow|connector`: the project made when there is none, the files added, the refusals (design decision 9)."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)


def test_a_new_flow_in_an_empty_folder_makes_the_project(project: Path) -> None:
    for path in (
        "pyproject.toml",
        "fcon.toml",
        ".gitignore",
        "conftest.py",
        "src/shop_flows/__init__.py",
        "src/shop_flows/orders_sync.py",
        "tests/test_orders_sync.py",
    ):
        assert (project / path).is_file(), path
    assert 'name = "shop-flows"' in (project / "pyproject.toml").read_text(encoding="utf-8")
    assert ".env" in (project / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "FCON_ENV_DEV_TOKEN=" in (project / ".env.example").read_text(encoding="utf-8").splitlines()
    flow = (project / "src/shop_flows/orders_sync.py").read_text(encoding="utf-8")
    assert 'fc.Dataset("orders-sync-records"' in flow
    assert 'MemoryDestination("orders-sync-destination")' in flow


def test_a_connector_is_added_to_the_project_with_its_kit_checks(project: Path, fcon: Fcon) -> None:
    code, output = fcon("new", "connector", "crm-api", "--json")
    assert code == 0, output
    assert json.loads(output)["files"] == ["src/shop_flows/crm_api.py", "tests/test_crm_api.py"]
    module = (project / "src/shop_flows/crm_api.py").read_text(encoding="utf-8")
    assert "class CrmApiSource(fc.Source)" in module and "class CrmApiDestination(fc.Destination)" in module
    assert "check_resend_after_crash" in (project / "tests/test_crm_api.py").read_text(encoding="utf-8")


def test_the_package_may_be_named_when_the_folder_cannot_name_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon
) -> None:
    folder = tmp_path / "Shop Flows"
    folder.mkdir()
    monkeypatch.chdir(folder)
    code, output = fcon("new", "flow", "orders-sync")
    assert code == 2 and "cannot name a package" in output and "--package" in output
    assert list(folder.iterdir()) == []
    code, output = fcon("new", "flow", "orders-sync", "--package", "shop-flows")
    assert code == 0, output
    assert (folder / "src/shop_flows/orders_sync.py").is_file()


def test_a_package_whose_module_is_a_python_keyword_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon
) -> None:
    monkeypatch.chdir(tmp_path)
    code, output = fcon("new", "flow", "orders-sync", "--package", "class", "--json")
    assert code == 2
    assert [each["code"] for each in json.loads(output)["findings"]] == ["bad-package-name"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["Orders", "../orders", "o" * 60])
def test_a_name_that_cannot_name_a_flow_is_refused(project: Path, fcon: Fcon, name: str) -> None:
    code, output = fcon("new", "flow", name, "--json")
    assert code == 2
    assert [each["code"] for each in json.loads(output)["findings"]] == ["bad-name"]


def test_a_file_that_exists_stops_it_before_anything_is_written(project: Path, fcon: Fcon) -> None:
    (project / "tests/test_crm.py").write_text("# mine\n", encoding="utf-8")
    code, output = fcon("new", "connector", "crm")
    assert code == 2 and "tests/test_crm.py exists already" in output
    assert not (project / "src/shop_flows/crm.py").exists()
    assert (project / "tests/test_crm.py").read_text(encoding="utf-8") == "# mine\n"


def test_a_project_without_a_name_adds_nothing(project: Path, fcon: Fcon) -> None:
    (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    code, output = fcon("new", "connector", "crm")
    assert code == 1 and "bad-pyproject" in output
    assert not (project / "src/shop_flows/crm.py").exists()
