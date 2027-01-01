"""The import rules between the workspace's packages (ADR 0002; ADR 0041; ADR 0067).

The flow library imports neither the server nor the command line, so a flow can run anywhere the
library is installed. The product's three packages never import a connector or template package
(`fcon-connector-<system>` and `fcon-template-<name>`, under `packages/connectors/` and
`packages/templates/`): a connector reaches the product only through the flow package that binds it.
A connector's or template's code imports only the flow library's public modules: never
`fcon_sdk.boundary` or `fcon_sdk.core`, nor a module inside `fcon_sdk.engine`, which any release may
change (the kit's modules say what is promised). Its own tests may.
"""

import ast
import importlib.util
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

import pytest

import fcon_cli
import fcon_sdk
import fcon_server

FORBIDDEN = ("fcon_server", "fcon_cli")
PRODUCT = (fcon_sdk, fcon_server, fcon_cli)
WORKSPACE = Path(__file__).parents[1]
# The import names of the built-in connector and template packages (ADR 0008).
BUILT_IN_PREFIXES = ("fcon_connector_", "fcon_template_")
KIT_FOLDERS = ("connectors", "templates")
INTERNAL = ("fcon_sdk.boundary", "fcon_sdk.core")  # and every module inside them
INTERNAL_INSIDE = ("fcon_sdk.engine",)  # the package itself is public (the test engine), what is inside it is not


def is_library_module(name: str) -> bool:
    """Whether `name` is a module of the flow library, not a name one of its modules gives."""
    if not name.startswith("fcon_sdk."):
        return False
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def imported_modules(source: Path) -> set[str]:
    """The modules a file imports, a flow library module named in `from <package> import <module>` included."""
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(each for alias in node.names if is_library_module(each := f"{node.module}.{alias.name}"))
    return names


def kit_import_names(workspace: Path) -> set[str]:
    """The top-level import names of the connector and template packages in a workspace's folders."""
    return {
        found.name
        for folder in KIT_FOLDERS
        for found in (workspace / "packages" / folder).glob("*/src/*")
        if found.is_dir() and not found.name.startswith((".", "_"))
    }


def connector_or_template_imports(sources: Iterable[Path], kit_names: set[str]) -> set[str]:
    """Each `file: module` of `sources` that imports a connector or template package."""
    return {
        f"{source.name}: {name}"
        for source in sources
        for name in imported_modules(source)
        if name.split(".")[0] in kit_names or name.startswith(BUILT_IN_PREFIXES)
    }


def is_internal(module: str) -> bool:
    """Whether `module` is one of the flow library's internal modules (ADR 0067)."""
    return module in INTERNAL or module.startswith(tuple(f"{each}." for each in (*INTERNAL, *INTERNAL_INSIDE)))


def internal_imports(sources: Iterable[Path], root: Path) -> set[str]:
    """Each `file: module` of `sources` that imports one of the flow library's internal modules."""
    return {
        f"{source.relative_to(root).as_posix()}: {name}"
        for source in sources
        for name in imported_modules(source)
        if is_internal(name)
    }


def kit_code(workspace: Path) -> list[Path]:
    """The code of the connector and template packages, their own tests left out (a template's project's tests count)."""
    return sorted(
        source for folder in KIT_FOLDERS for source in (workspace / "packages" / folder).glob("*/src/**/*.py")
    )


def test_the_flow_library_imports_neither_the_server_nor_the_command_line():
    library = Path(fcon_sdk.__file__).parent

    found = {
        f"{source.relative_to(library)}: {name}"
        for source in library.rglob("*.py")
        for name in imported_modules(source)
        if name.split(".")[0] in FORBIDDEN
    }

    assert not found, f"fcon_sdk imports {sorted(found)}"


def package_sources(package: ModuleType) -> list[Path]:
    return sorted(Path(str(package.__file__)).parent.rglob("*.py"))


def test_the_product_never_imports_a_connector_or_template_package():
    sources = [source for package in PRODUCT for source in package_sources(package)]

    found = connector_or_template_imports(sources, kit_import_names(WORKSPACE))

    assert not found, f"the product imports {sorted(found)}"


def test_the_rule_sees_a_built_in_connector_package_by_its_name(tmp_path: Path):
    source = tmp_path / "listing.py"
    source.write_text("from fcon_connector_till.package import till\n", encoding="utf-8")

    assert connector_or_template_imports([source], set()) == {"listing.py: fcon_connector_till.package"}


def test_the_rule_sees_a_package_in_the_workspaces_connector_folders(tmp_path: Path):
    (tmp_path / "packages" / "templates" / "loyalty" / "src" / "loyalty_points").mkdir(parents=True)
    source = tmp_path / "listing.py"
    source.write_text("import loyalty_points.members\n", encoding="utf-8")

    assert connector_or_template_imports([source], kit_import_names(tmp_path)) == {"listing.py: loyalty_points.members"}


def test_a_connector_or_template_imports_only_the_flow_librarys_public_modules():
    found = internal_imports(kit_code(WORKSPACE), WORKSPACE)

    assert not found, f"these import internal modules of fcon_sdk; use fcon_sdk.kit instead: {sorted(found)}"


@pytest.mark.parametrize(
    ("module", "internal"),
    [
        ("fcon_sdk.boundary.web", True),
        ("fcon_sdk.core", True),
        ("fcon_sdk.engine.clock", True),
        ("fcon_sdk.engine", False),
        ("fcon_sdk.kit.web", False),
        ("fcon_sdk.testing", False),
        ("fcon_sdk.boundaries", False),
    ],
)
def test_the_rule_knows_the_internal_modules(module: str, internal: bool):
    assert is_internal(module) is internal


def test_the_rule_sees_an_internal_import_in_a_connectors_code(tmp_path: Path):
    code = tmp_path / "packages" / "connectors" / "fcon-connector-till" / "src" / "fcon_connector_till"
    code.mkdir(parents=True)
    (code / "calls.py").write_text("from fcon_sdk.boundary.web import WebAnswer\n", encoding="utf-8")

    assert internal_imports(kit_code(tmp_path), tmp_path) == {
        "packages/connectors/fcon-connector-till/src/fcon_connector_till/calls.py: fcon_sdk.boundary.web"
    }


@pytest.mark.parametrize(
    ("line", "internal"),
    [
        ("from fcon_sdk import core\n", {"fcon_sdk.core"}),
        ("from fcon_sdk.engine import clock\n", {"fcon_sdk.engine.clock"}),
        ("from fcon_sdk.engine import MemoryEngine\n", set[str]()),
        ("from fcon_sdk.kit import web\n", set[str]()),
    ],
    ids=["library-package", "engine-module", "engine-name", "kit-module"],
)
def test_the_rule_sees_an_internal_module_imported_from_its_package(tmp_path: Path, line: str, internal: set[str]):
    source = tmp_path / "calls.py"
    source.write_text(line, encoding="utf-8")

    assert {each.split(": ")[1] for each in internal_imports([source], tmp_path)} == internal
