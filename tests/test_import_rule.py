"""The import rules between the workspace's packages (ADR 0002; ADR 0041).

The flow library imports neither the server nor the command line, so a flow can run anywhere the
library is installed. The product's three packages never import a connector or template package
(`fcon-connector-<system>` and `fcon-template-<name>`, under `packages/connectors/` and
`packages/templates/`): a connector reaches the product only through the flow package that binds it.
"""

import ast
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

import fcon_cli
import fcon_sdk
import fcon_server

FORBIDDEN = ("fcon_server", "fcon_cli")
PRODUCT = (fcon_sdk, fcon_server, fcon_cli)
WORKSPACE = Path(__file__).parents[1]
# The import names of the built-in connector and template packages (ADR 0008).
BUILT_IN_PREFIXES = ("fcon_connector_", "fcon_template_")
KIT_FOLDERS = ("connectors", "templates")


def imported_modules(source: Path) -> set[str]:
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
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
