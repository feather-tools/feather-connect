"""A developer's project: where it is, its files, and its package's declarations (design decisions 1 to 3; ADR 0027).

A project is the folder holding `fcon.toml`, found from the current folder upwards. Its
package's name and version are `pyproject.toml`'s; its code is `src/<module>`. `fcon.toml` holds
`contract` and `[settings.<dataset or route>]`; `fcon.local.toml` (git-ignored) the same tables
and `[secrets]`. A file that cannot be read is a finding, never a traceback. The declarations
are imported in this process from `src`, fresh each time.
"""

import importlib
import sys
import tomllib
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding, Report, UsedWronglyError
from fcon_sdk import Declarations, import_declarations

PROJECT_FILE = "fcon.toml"
LOCAL_FILE = "fcon.local.toml"
PYPROJECT = "pyproject.toml"
SECRET_VARIABLE = "FCON_SECRET_"  # noqa: S105  # a prefix, not a secret; a secret's value from the environment: FCON_SECRET_CRM_TOKEN

type Table = dict[str, object]


def as_table(value: object) -> Table:
    """`value` when it is a TOML table, else an empty one."""
    return cast(Table, value) if isinstance(value, dict) else {}


@dataclass
class Project:
    """A project as its files say: its folder, its package's name and version, and its two settings files."""

    root: Path
    package: str = ""
    version: str = ""
    project_file: Table = field(default_factory=dict[str, object])
    local_file: Table = field(default_factory=dict[str, object])

    @property
    def module(self) -> str:
        """The package's module, its name with `-` as `_`: shop-flows → shop_flows."""
        return self.package.replace("-", "_")


def find_root(start: Path) -> Path | None:
    """The folder holding `fcon.toml`: `start` or the nearest one above it; None when there is none."""
    for folder in (start, *start.parents):
        if (folder / PROJECT_FILE).is_file():
            return folder
    return None


def require_root(start: Path) -> Path:
    """The project's folder from `start`; raises `UsedWronglyError` when there is no project here."""
    root = find_root(start)
    if root is None:
        raise UsedWronglyError(
            "no-project",
            str(start),
            f"there is no Feather Connect project here: no {PROJECT_FILE} in this folder or above it",
            "Run the command in a project's folder, or start one with: fcon new flow <name>",
        )
    return root


def load_toml(path: Path) -> Table:
    """The TOML file at `path` as a table, read as UTF-8 with or without a byte-order mark.

    Windows PowerShell 5.1's `Set-Content -Encoding utf8`, and some editors, start the file with
    one, which TOML itself refuses. Raises `TOMLDecodeError`, `UnicodeDecodeError` or `OSError`.
    """
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


def read_toml(path: Path, report: Report) -> Table:
    """The TOML file at `path` as a table; {} when it is missing, or not TOML (then a finding says so)."""
    if not path.is_file():
        return {}
    try:
        return load_toml(path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as err:
        report.add(
            Finding(
                Level.ERROR,
                "bad-toml",
                path.name,
                f"{path.name} cannot be read as TOML: {err}",
                "Correct it: TOML in UTF-8 (toml.io).",
            )
        )
        return {}


def _package_of(pyproject: Table, report: Report) -> tuple[str, str]:
    """The package's name and version from `[project]`; empty, with a finding, when either is missing."""
    section = as_table(pyproject.get("project"))
    name, version = section.get("name"), section.get("version")
    if isinstance(name, str) and isinstance(version, str) and name and version:
        return name, version
    report.add(
        Finding(
            Level.ERROR,
            "bad-pyproject",
            PYPROJECT,
            f"{PYPROJECT} does not give the package's name and version",
            'Give them under [project]: name = "shop-flows" and version = "0.1.0".',
        )
    )
    return "", ""


def load(root: Path, report: Report) -> Project:
    """The project in `root`, its files read; a file that cannot be read adds a finding to `report`."""
    package, version = _package_of(read_toml(root / PYPROJECT, report), report)
    return Project(
        root,
        package,
        version,
        read_toml(root / PROJECT_FILE, report),
        read_toml(root / LOCAL_FILE, report),
    )


def settings_tables(file: Table) -> dict[str, Table]:
    """The `[settings.<name>]` tables of a settings file, by dataset or route name; anything else is left out."""
    settings = file.get("settings")
    if not isinstance(settings, dict):
        return {}
    return {
        str(name): dict(values)  # pyright: ignore[reportUnknownArgumentType]
        for name, values in settings.items()  # pyright: ignore[reportUnknownVariableType]
        if isinstance(values, dict)
    }


def run_values(project: Project) -> dict[str, Table]:
    """Each connector's settings for a local run: the project's, with the local file's laid over them."""
    values = settings_tables(project.project_file)
    for name, local in settings_tables(project.local_file).items():
        values[name] = {**values.get(name, {}), **local}
    return values


def secret_values(names: set[str], project: Project, environ: Mapping[str, str]) -> dict[str, str]:
    """The values of the named secrets: `FCON_SECRET_<NAME>` from the environment, else `fcon.local.toml`'s `[secrets]`."""
    local = as_table(project.local_file.get("secrets"))
    found: dict[str, str] = {}
    for name in names:
        variable = SECRET_VARIABLE + name.upper().replace("-", "_")
        value = environ.get(variable, local.get(name))
        if isinstance(value, str):
            found[name] = value
    return found


@contextmanager
def importing(project: Project) -> Generator[None]:
    """While it lasts, the package imports from the project's `src`; then it leaves the path and `sys.modules`.

    `fcon run` runs the flow inside it, so a connector's own imports at run time find the package.
    """
    folder, module = project.root / "src", project.module
    sys.path.insert(0, str(folder))
    importlib.invalidate_caches()  # files written since the last import are found
    try:
        yield
    finally:
        sys.path.remove(str(folder))
        for name in [each for each in sys.modules if each == module or each.startswith(module + ".")]:
            del sys.modules[name]


def declarations(project: Project) -> Declarations:
    """The package's declarations, imported fresh from the project's `src`.

    Raises `FlowCodeError` for a module that cannot be imported, a mistake in a declaration, or
    a name two declarations share.
    """
    with importing(project):
        return import_declarations(project.module)
