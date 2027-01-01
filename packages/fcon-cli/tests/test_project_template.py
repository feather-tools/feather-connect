"""Tests of `fcon new --template <name>`: the copy of a template's project, renamed, and the refusals.

Most tests copy a small template of their own, `demo-feed`, given to `from_template` as a folder;
the tests through the command line use the templates installed beside `fcon`.
"""

import json
import sys
import tomllib
import zipfile
from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from fcon_cli.project import from_template as from_template_module
from fcon_cli.project.findings import UsedWronglyError
from fcon_cli.project.from_template import from_template, installed_templates

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEMO_PYPROJECT = '[project]\nname = "demo-feed"\nversion = "0.1.0"\ndependencies = ["fcon-sdk"]\n'
DEMO_FLOWS = '"""The flows of demo_feed."""\n\nfrom demo_feed import helpers\n'


DEMO_FILES = [
    "fcon.toml",
    "pyproject.toml",
    "src/shop_feed/__init__.py",
    "src/shop_feed/flows.py",
    "tests/test_flows.py",
    ".env.example",
]


def template(root: Path, pyproject: str, module: str) -> Path:
    """The project of a template under `root`, whose pyproject.toml is `pyproject` and whose module is `module`."""
    project = root / "templates" / module / "project"
    (project / "src" / module).mkdir(parents=True)
    (project / "tests").mkdir()
    (project / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (project / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (project / "src" / module / "__init__.py").write_text(f'"""{module}."""\n', encoding="utf-8")
    (project / "src" / module / "flows.py").write_text(DEMO_FLOWS.replace("demo_feed", module), encoding="utf-8")
    (project / "tests/test_flows.py").write_text(f"from {module}.flows import helpers\n", encoding="utf-8")
    return project


def copied_name(folder: Path) -> str:
    """The package name the copy's pyproject.toml declares."""
    return tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]["name"]


@pytest.fixture
def demo(tmp_path: Path) -> Path:
    """The project of the template `demo-feed`: its package `demo-feed`, its module `demo_feed`."""
    return template(tmp_path, DEMO_PYPROJECT, "demo_feed")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """An empty folder named shop-feed."""
    made = tmp_path / "shop-feed"
    made.mkdir()
    return made


def test_the_copy_is_named_after_its_folder(demo: Path, folder: Path) -> None:
    report = from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert report.ok
    assert 'name = "shop-feed"' in (folder / "pyproject.toml").read_text(encoding="utf-8")
    assert (folder / "src/shop_feed/flows.py").read_text(encoding="utf-8") == DEMO_FLOWS.replace(
        "demo_feed", "shop_feed"
    )
    assert (folder / "tests/test_flows.py").read_text(encoding="utf-8") == "from shop_feed.flows import helpers\n"
    assert not (folder / "src/demo_feed").exists()


def test_a_template_whose_package_name_is_its_module_name_is_renamed(tmp_path: Path, folder: Path) -> None:
    plain = template(tmp_path, '[project]\nname = "demo"\nversion = "0.1.0"\n', "demo")
    report = from_template(folder, "demo", None, {"demo": plain})
    assert report.data["package"] == "shop-feed"
    assert copied_name(folder) == "shop-feed"


def test_a_name_in_single_quotes_is_renamed(tmp_path: Path, folder: Path) -> None:
    quoted = template(tmp_path, "[project]\nname='demo-feed'  # the template\nversion = '0.1.0'\n", "demo_feed")
    from_template(folder, "demo-feed", None, {"demo-feed": quoted})
    assert copied_name(folder) == "shop-feed"
    assert "  # the template\n" in (folder / "pyproject.toml").read_text(encoding="utf-8")


def test_a_name_the_copy_cannot_change_stops_it_before_anything_is_written(tmp_path: Path, folder: Path) -> None:
    literal = template(tmp_path, '[project]\nname = """demo-feed"""\nversion = "0.1.0"\n', "demo_feed")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": literal})
    assert refused.value.finding.code == "template-name"
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
    ("pyproject", "wrong"),
    [
        (None, "has no pyproject.toml"),
        ("[project\nname = 'demo-feed'\n", "pyproject.toml is not TOML"),
        ('[tool.demo]\nname = "demo-feed"\n', "pyproject.toml has no [project] name"),
        ('project = "demo-feed"\n', "pyproject.toml has no [project] name"),
    ],
)
def test_a_template_without_a_package_name_is_refused_before_anything_is_written(
    demo: Path, folder: Path, pyproject: str | None, wrong: str
) -> None:
    if pyproject is None:
        (demo / "pyproject.toml").unlink()
    else:
        (demo / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": demo})
    finding = refused.value.finding
    assert finding.code == "template-broken"
    assert f"the template demo-feed {wrong}" in finding.message
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("package", ["class", "async"])
def test_a_package_whose_module_is_a_python_keyword_stops_the_copy(demo: Path, folder: Path, package: str) -> None:
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", package, {"demo-feed": demo})
    assert refused.value.finding.code == "bad-package-name"
    assert list(folder.iterdir()) == []


def test_an_unknown_template_is_named_with_the_templates_there_are(demo: Path, folder: Path) -> None:
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-fed", None, {"demo-feed": demo, "other-feed": demo})
    finding = refused.value.finding
    assert finding.code == "no-such-template"
    assert "there is no template demo-fed" in finding.message
    assert "demo-feed, other-feed" in finding.fix
    assert list(folder.iterdir()) == []


def test_with_no_template_installed_it_says_so(folder: Path) -> None:
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {})
    assert refused.value.finding.fix == "No template is installed beside fcon."


def test_a_folder_holding_a_project_is_left_as_it_was(demo: Path, folder: Path) -> None:
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (folder / "pyproject.toml").write_text('[project]\nname = "shop-feed"\nversion = "0.1.0"\n', encoding="utf-8")
    before = {path: path.read_bytes() for path in folder.rglob("*")}
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert refused.value.finding.message == "the folder already holds the project shop-feed"
    assert {path: path.read_bytes() for path in folder.rglob("*")} == before


def test_a_project_without_a_package_name_is_named_by_its_folder(demo: Path, folder: Path) -> None:
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert refused.value.finding.message == "the folder already holds the project shop-feed"


def test_a_file_that_exists_stops_the_copy_before_anything_is_written(demo: Path, folder: Path) -> None:
    (folder / "tests").mkdir()
    (folder / "tests/test_flows.py").write_text("# mine\n", encoding="utf-8")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert refused.value.finding.code == "exists"
    assert "tests/test_flows.py exists already" in refused.value.finding.message
    assert sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*")) == ["tests", "tests/test_flows.py"]
    assert (folder / "tests/test_flows.py").read_text(encoding="utf-8") == "# mine\n"


def test_a_file_where_the_copy_needs_a_folder_stops_it_before_anything_is_written(demo: Path, folder: Path) -> None:
    (folder / "tests").write_text("# a file, not a folder\n", encoding="utf-8")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert refused.value.finding.code == "exists"
    assert "tests is a file" in refused.value.finding.message
    assert [path.name for path in folder.iterdir()] == ["tests"]


def test_compiled_python_is_not_copied(demo: Path, folder: Path) -> None:
    (demo / "src/demo_feed/__pycache__").mkdir()
    (demo / "src/demo_feed/__pycache__/flows.cpython-314.pyc").write_bytes(b"\x00compiled")
    (demo / "src/demo_feed/stray.pyc").write_bytes(b"\x00compiled")
    from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert list(folder.rglob("*.pyc")) == []
    assert not (folder / "src/shop_feed/__pycache__").exists()


def test_a_file_that_is_not_text_is_copied_as_it_is(demo: Path, folder: Path) -> None:
    (demo / "logo.png").write_bytes(b"\x89PNG\r\n\xff demo_feed")
    from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert (folder / "logo.png").read_bytes() == b"\x89PNG\r\n\xff demo_feed"


def test_a_path_leaving_the_folder_is_refused(tmp_path: Path, folder: Path) -> None:
    archive = tmp_path / "escaping.zip"  # a zip's paths may climb, as a folder's cannot
    with zipfile.ZipFile(archive, "w") as made:
        made.writestr("project/pyproject.toml", DEMO_PYPROJECT)
        made.writestr("project/../outside.txt", "escaped\n")
    escaping = zipfile.Path(zipfile.ZipFile(archive), "project/")
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-feed", None, {"demo-feed": escaping})
    assert refused.value.finding.code == "path-outside"
    assert list(folder.iterdir()) == []
    assert not (folder.parent / "outside.txt").exists()


def test_the_command_line_refuses_a_template_it_does_not_have(
    folder: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon
) -> None:
    monkeypatch.chdir(folder)
    code, output = fcon("new", "--template", "no-such-feed", "--json")
    assert code == 2
    assert [each["code"] for each in json.loads(output)["findings"]] == ["no-such-template"]
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
    "arguments", [("new", "--template", "demo-feed", "flow", "orders-sync"), ("new", "flow"), ("new",)]
)
def test_new_takes_a_template_or_a_kind_and_a_name(
    folder: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon, arguments: tuple[str, ...]
) -> None:
    monkeypatch.chdir(folder)
    code, output = fcon(*arguments, "--json")
    assert code == 2
    assert [each["code"] for each in json.loads(output)["findings"]] == ["usage"]
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [
        "erp-materials-to-pos",
        "pos-sales-posting",
        "table-to-warehouse",
        "api-to-warehouse",
        "webhook-to-api",
        "currency-rates",
    ],
)
def test_an_installed_template_becomes_the_folders_own_package(
    folder: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon, name: str
) -> None:
    monkeypatch.chdir(folder)
    code, output = fcon("new", "--template", name, "--json")
    assert code == 0, output
    answer = json.loads(output)
    assert answer["package"] == "shop-feed"
    assert "src/shop_feed/flows.py" in answer["files"]
    assert 'name = "shop-feed"' in (folder / "pyproject.toml").read_text(encoding="utf-8")
    module = name.replace("-", "_")
    still_named = [path for path in folder.rglob("*") if path.is_file() and module in path.read_text("utf-8")]
    assert still_named == []


@pytest.mark.parametrize(
    "left_out",
    [
        ".venv/pyvenv.cfg",
        ".pytest_cache/README.md",
        ".ruff_cache/CACHEDIR.TAG",
        "dist/demo_feed-0.1.0.tar.gz",
        "build/lib/flows.py",
        "src/demo_feed.egg-info/PKG-INFO",
        ".env",
        ".env.local",
        "src/demo_feed/.env.production",
    ],
)
def test_a_developers_own_files_in_the_template_are_not_copied(demo: Path, folder: Path, left_out: str) -> None:
    (demo / left_out).parent.mkdir(parents=True, exist_ok=True)
    (demo / left_out).write_text("secret = 1\n", encoding="utf-8")
    report = from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert report.data["files"] == DEMO_FILES


def test_an_example_environment_file_is_copied(demo: Path, folder: Path) -> None:
    (demo / ".env.example").write_text("FCON_DATABASE_URL=\n", encoding="utf-8")
    from_template(folder, "demo-feed", None, {"demo-feed": demo})
    assert (folder / ".env.example").is_file()


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Two templates installed: `demo-feed`, importable as `templates.demo_feed`, and `broken-feed`, whose module is missing."""
    template(tmp_path, DEMO_PYPROJECT, "demo_feed")
    (tmp_path / "templates" / "demo_feed" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    found = [
        EntryPoint("broken-feed", "no_such_template_module", "fcon.templates"),
        EntryPoint("demo-feed", "templates.demo_feed", "fcon.templates"),
    ]

    def entry_points(group: str) -> list[EntryPoint]:
        return found if group == "fcon.templates" else []

    monkeypatch.setattr(from_template_module, "entry_points", entry_points)
    yield
    for imported in ("templates", "templates.demo_feed"):  # the next test's templates are in its own folder
        sys.modules.pop(imported, None)


@pytest.mark.usefixtures("installed")
def test_a_broken_template_beside_does_not_stop_copying_another(folder: Path) -> None:
    report = from_template(folder, "demo-feed", None, installed_templates())
    assert report.data["files"] == DEMO_FILES


@pytest.mark.usefixtures("installed")
def test_a_broken_template_is_listed_among_the_templates_there_are(folder: Path) -> None:
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "demo-fed", None, installed_templates())
    assert "broken-feed, demo-feed" in refused.value.finding.fix


@pytest.mark.usefixtures("installed")
def test_a_broken_template_chosen_is_refused_with_how_to_mend_it(folder: Path) -> None:
    with pytest.raises(UsedWronglyError) as refused:
        from_template(folder, "broken-feed", None, installed_templates())
    finding = refused.value.finding
    assert finding.code == "template-broken"
    assert "broken-feed" in finding.message
    assert "Reinstall" in finding.fix
    assert list(folder.iterdir()) == []
