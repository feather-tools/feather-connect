"""`fcon new flow|connector <name>`: a new flow or connector, with its tests, from the templates in `skeleton/` (R1.3; design decision 9).

In a folder with no project it first makes one, named after the folder or `--package`: its
`pyproject.toml`, `fcon.toml`, a `conftest.py` turning the test kit on (ADR 0026), a `.gitignore`
naming `.env`, a `.env.example` for the developer's own hub, and the package's `__init__.py`. A flow
gets a module and a test that pass at once; a connector a module with its settings, a source and a destination, and
the connector kit's checks. Names are catalog names, so no file lands outside the project. A
file that exists stops the command before anything is written.
"""

import keyword
import re
from importlib import resources
from pathlib import Path
from string import Template

from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.project.layout import PROJECT_FILE, PYPROJECT, Project, find_root, load
from fcon_sdk import FlowCodeError
from fcon_sdk.declarations import check_name

ENV_EXAMPLE = ".env.example"
_PACKAGE = re.compile(r"[a-z][a-z0-9-]{0,63}")  # the catalog's rule for a package's name
_FLOW_SUFFIXES = ("-records", "-destination")  # the new flow's dataset and route are named after it


def _template(name: str, names: dict[str, str]) -> str:
    """The template `skeleton/<name>.tmpl`, its `$names` filled in."""
    text = (resources.files("fcon_cli.project") / "skeleton" / f"{name}.tmpl").read_text(encoding="utf-8")
    return Template(text).substitute(names)


def _checked(kind: str, name: str) -> str:
    """`name` when it can name a `kind` (and, for a flow, its dataset and route); else `UsedWronglyError`."""
    try:
        check_name(kind, name)
        if kind == "flow":
            for suffix in _FLOW_SUFFIXES:
                check_name(kind, name + suffix)
    except FlowCodeError as err:
        raise UsedWronglyError("bad-name", f"fcon new {kind}", err.message, err.fix) from None
    return name


def package_name(folder: Path, package: str | None) -> str:
    """A new project's package name: `package`, else the folder's; `UsedWronglyError` when it cannot name a package.

    A name whose module would be a Python keyword (`class`) cannot: the module could not be imported.
    """
    name = package or folder.name
    if not _PACKAGE.fullmatch(name) or keyword.iskeyword(name.replace("-", "_")):
        raise UsedWronglyError(
            "bad-package-name",
            "fcon new",
            f"{name!r} cannot name a package",
            "Give the package a name with --package: a letter, then up to 63 of a-z, 0-9 and -, such as shop-flows; "
            "not a word of Python, such as class.",
        )
    return name


def env_example() -> str:
    """A new project's `.env.example`: the address and token of the developer's own hub, to copy to `.env`."""
    return _template("env.example", {})


def _project_files(folder: Path, package: str | None) -> tuple[str, dict[str, str]]:
    """The new project's name and files, for a folder with none; `UsedWronglyError` when it has no usable name."""
    name = package_name(folder, package)
    names = {"package": name}
    module = name.replace("-", "_")
    return name, {
        PYPROJECT: _template("pyproject.toml", names),
        PROJECT_FILE: _template("fcon.toml", names),
        ".gitignore": _template("gitignore", names),
        ENV_EXAMPLE: env_example(),
        "conftest.py": _template("conftest.py", names),
        f"src/{module}/__init__.py": _template("package_init.py", names),
    }


def _flow_files(module: str, flow: str) -> dict[str, str]:
    """The new flow's module and its test."""
    flow_module = flow.replace("-", "_")
    names = {
        "flow": flow,
        "flow_module": flow_module,
        "module": module,
        "dataset": flow + _FLOW_SUFFIXES[0],
        "destination": flow + _FLOW_SUFFIXES[1],
    }
    return {
        f"src/{module}/{flow_module}.py": _template("flow.py", names),
        f"tests/test_{flow_module}.py": _template("flow_test.py", names),
    }


def _connector_files(module: str, connector: str) -> dict[str, str]:
    """The new connector's module and its connector kit checks."""
    connector_module = connector.replace("-", "_")
    klass = "".join(part.capitalize() for part in re.split(r"[-_]", connector))
    names = {"connector": connector, "connector_module": connector_module, "module": module, "klass": klass}
    return {
        f"src/{module}/{connector_module}.py": _template("connector.py", names),
        f"tests/test_{connector_module}.py": _template("connector_test.py", names),
    }


def _write(root: Path, files: dict[str, str]) -> None:
    """Writes the files under `root`, after checking none exists; `UsedWronglyError` for the first that does."""
    for path in files:
        if (root / path).exists():
            raise UsedWronglyError(
                "exists",
                path,
                f"{path} exists already, and fcon new never writes over a file",
                "Choose another name, or move the file away first.",
            )
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8", newline="\n")


def new(start: Path, kind: str, name: str, package: str | None = None) -> Report:
    """`fcon new <kind> <name>`: adds a flow or a connector to the project found from `start`, making it when there is none.

    Raises `UsedWronglyError` for a name that cannot be used, or a file that exists already.
    """
    report = Report("new")
    _checked(kind, name)
    root = find_root(start)
    files: dict[str, str] = {}
    if root is None:
        root = start
        project_name, files = _project_files(start, package)
        report.lines.append(
            f"made the project {project_name}: copy .env.example to .env for your own hub's address and token."
        )
    else:
        project = load(root, report)
        if not project.package:
            return report
        project_name = project.package
    module = Project(root, project_name).module
    added = _flow_files(module, name) if kind == "flow" else _connector_files(module, name)
    _write(root, files | added)
    report.lines.append(f"added the {kind} {name}: {', '.join(added)}.")
    report.data = {"package": project_name, "files": list(files | added)}
    return report
