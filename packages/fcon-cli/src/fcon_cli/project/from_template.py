"""`fcon new --template <name>`: a new project, copied from a template installed beside `fcon` (R13.11, R13.18).

A template is a package that names a module under the entry point group `fcon.templates`; the
module holds a complete project in its folder `project/`. The copy writes every file of it into
the folder and makes it the developer's own: the template's module folder
(`src/erp_materials_to_pos`) takes the new module's name, the template's module name is replaced
in every text file, and its package name in `pyproject.toml`, checked by reading the file back.
A template without a `.env.example` gets the one every new project has. The template's names are read from its own `pyproject.toml`, never assumed.
"""

import re
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.metadata import entry_points
from importlib.resources.abc import Traversable
from pathlib import Path, PurePosixPath

from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.project.layout import PYPROJECT, find_root, load
from fcon_cli.project.new import ENV_EXAMPLE, env_example, package_name

TEMPLATE_GROUP = "fcon.templates"  # the entry point group a template package names its module under
TEMPLATE_PROJECT = "project"  # the folder of a template's module that holds its project
# The workspace installs a template editable, so a copy reads its folder in the checkout, where a
# developer may have run it in place: their secrets and what the tools generated stay out of a copy.
LEFT_OUT = {
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "dist",
    "build",
    "fcon.local.toml",
}  # the last: a maintainer's old local settings, which held secrets
LEFT_OUT_ENDINGS = (".pyc", ".egg-info")
PRIVATE_ENV = ".env"  # private environment files, `.env` and `.env.<name>`; one ending `.example` is copied


@dataclass(frozen=True)
class Names:
    """A project's package name (`erp-materials-to-pos`) and its module's (`erp_materials_to_pos`)."""

    package: str

    @property
    def module(self) -> str:
        """The module's name: the package's, with `-` as `_`."""
        return self.package.replace("-", "_")


class _Installed(Mapping[str, Traversable]):
    """The templates installed beside `fcon`, by name; a template's module is imported only when its project is asked for.

    The names come from the packages' metadata alone, so one broken template stops neither the
    copy of another nor the list of names.
    """

    def __init__(self) -> None:
        """Reads the entry points of the group `fcon.templates`."""
        self._modules = {each.name: each.value for each in entry_points(group=TEMPLATE_GROUP)}

    def __getitem__(self, name: str) -> Traversable:
        """The project of the template `name`; `UsedWronglyError` when its module cannot be imported."""
        module = self._modules[name]
        try:
            return resources.files(module) / TEMPLATE_PROJECT
        except Exception as err:  # a third-party template's import may raise anything
            raise _broken(name, f"cannot be loaded ({type(err).__name__}: {err})") from err

    def __contains__(self, name: object) -> bool:
        """Whether a template is named `name`, without importing it."""
        return name in self._modules

    def __iter__(self) -> Iterator[str]:
        """The templates' names."""
        return iter(self._modules)

    def __len__(self) -> int:
        """How many templates there are."""
        return len(self._modules)


def installed_templates() -> Mapping[str, Traversable]:
    """The project of each template installed beside `fcon`, by its name in the entry point group `fcon.templates`."""
    return _Installed()


def _template_project(template: str, templates: Mapping[str, Traversable]) -> Traversable:
    """The project of the template named `template`; `UsedWronglyError`, naming the templates there are, when none is."""
    if template in templates:
        return templates[template]
    there_are = ", ".join(sorted(templates))
    raise UsedWronglyError(
        "no-such-template",
        f"template {template}",
        f"there is no template {template}",
        f"Name one of the templates installed: {there_are}." if templates else "No template is installed beside fcon.",
    )


def _broken(template: str, wrong: str) -> UsedWronglyError:
    """The refusal of the template `template`, which is installed but cannot be used: `wrong` says why."""
    return UsedWronglyError(
        "template-broken",
        f"template {template}",
        f"the template {template} {wrong}",
        f"Reinstall the package that holds the template {template}, or choose another template.",
    )


def _template_names(template: str, project: Traversable) -> Names:
    """The names of the template `template`, from its project's pyproject.toml; `UsedWronglyError` when it cannot give them."""
    try:
        text = (project / PYPROJECT).read_text(encoding="utf-8")
    except OSError:
        raise _broken(template, f"has no {PYPROJECT}") from None
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise _broken(template, f"{PYPROJECT} is not TOML ({err})") from err
    match parsed:
        case {"project": {"name": str() as name}}:
            return Names(name)
        case _:
            raise _broken(template, f"{PYPROJECT} has no [project] name")


def _refuse_a_project(start: Path) -> None:
    """Raises `UsedWronglyError` when `start`, or a folder above it, already holds a project."""
    root = find_root(start)
    if root is None:
        return
    held = load(root, Report("new")).package or root.name
    raise UsedWronglyError(
        "exists",
        str(root),
        f"the folder already holds the project {held}",
        "Start a project from a template in an empty folder of its own.",
    )


def is_left_out(name: str) -> bool:
    """Whether a file or folder named `name` stays out of a copy: a developer's own, or generated by the tools."""
    private_env = (name == PRIVATE_ENV or name.startswith(f"{PRIVATE_ENV}.")) and not name.endswith(".example")
    return name in LEFT_OUT or name.endswith(LEFT_OUT_ENDINGS) or private_env


def _files(folder: Traversable, at: PurePosixPath) -> Iterator[tuple[PurePosixPath, Traversable]]:
    """Every file under `folder` but those `LEFT_OUT`, by its path relative to the template's project."""
    for entry in sorted(folder.iterdir(), key=lambda each: each.name):
        path = at / entry.name
        if is_left_out(entry.name):
            continue
        if entry.is_dir():
            yield from _files(entry, path)
        else:
            yield path, entry


def _copied(path: PurePosixPath, content: bytes, old: Names, new: Names) -> str | bytes:
    """A file of the template as the copy writes it: a text file with the `old` names replaced by the `new`; else as it is."""
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return content
    text = text.replace("\r\n", "\n")
    if path == PurePosixPath(PYPROJECT):
        return _renamed_pyproject(text, old, new)
    return text.replace(old.module, new.module)


def _renamed_pyproject(text: str, old: Names, new: Names) -> str:
    """The template's pyproject.toml naming the `new` package, the `old` module replaced elsewhere; else `UsedWronglyError`.

    The name's line is set apart from the module's replacement, which would otherwise change a
    name equal to the module's (`demo`) before it is found. The file's other text is kept.
    """
    line = re.compile(rf"^(name\s*=\s*)([\"']){re.escape(old.package)}\2", re.MULTILINE).search(text)
    if line is None:
        renamed = text.replace(old.module, new.module)
    else:
        named = f"{line[1]}{line[2]}{new.package}{line[2]}"
        renamed = text[: line.start()].replace(old.module, new.module) + named
        renamed += text[line.end() :].replace(old.module, new.module)
    if tomllib.loads(renamed).get("project", {}).get("name") != new.package:
        raise UsedWronglyError(
            "template-name",
            PYPROJECT,
            f"the template's {PYPROJECT} writes its package name in a way fcon new cannot change",
            f'Ask the template\'s authors to write it on a line of its own, as name = "{old.package}".',
        )
    return renamed


def _refuse_in_the_way(start: Path, target: PurePosixPath) -> None:
    """Raises `UsedWronglyError` when the file `target` exists under `start`, or a file stands where one of its folders goes."""
    for folder in reversed(target.parents[:-1]):
        if (start / folder).exists() and not (start / folder).is_dir():
            raise UsedWronglyError(
                "exists",
                folder.as_posix(),
                f"{folder.as_posix()} is a file, and the copy needs a folder there",
                "Start the project in an empty folder, or move the file away first.",
            )
    if (start / target).exists():
        raise UsedWronglyError(
            "exists",
            target.as_posix(),
            f"{target.as_posix()} exists already, and fcon new never writes over a file",
            "Start the project in an empty folder, or move the file away first.",
        )


def _planned(start: Path, project: Traversable, old: Names, new: Names) -> dict[str, str | bytes]:
    """What the copy writes, by path relative to `start`; `UsedWronglyError` for a path leaving it, or a file in the way."""
    planned: dict[str, str | bytes] = {}
    inside = start.resolve()
    for path, entry in _files(project, PurePosixPath()):
        target = PurePosixPath(*(new.module if part == old.module else part for part in path.parts)).as_posix()
        if not (start / target).resolve().is_relative_to(inside):
            raise UsedWronglyError(
                "path-outside",
                target,
                f"the template's file {target} would be written outside the folder",
                "Use another template, or ask its authors to keep its files inside its project.",
            )
        _refuse_in_the_way(start, PurePosixPath(target))
        planned[target] = _copied(path, entry.read_bytes(), old, new)
    if ENV_EXAMPLE not in planned:
        _refuse_in_the_way(start, PurePosixPath(ENV_EXAMPLE))
        planned[ENV_EXAMPLE] = env_example()
    return planned


def from_template(start: Path, template: str, package: str | None, templates: Mapping[str, Traversable]) -> Report:
    """`fcon new --template <template>`: the template's project copied into `start`, named after it or `package`.

    Raises `UsedWronglyError`, having written nothing, for a template not in `templates` or broken, a name
    that cannot name a package, a folder holding a project, a file that exists or a path leaving it.
    """
    report = Report("new")
    project = _template_project(template, templates)
    old = _template_names(template, project)
    new = Names(package_name(start, package))
    _refuse_a_project(start)
    planned = _planned(start, project, old, new)
    for path, content in planned.items():
        (start / path).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            (start / path).write_text(content, encoding="utf-8", newline="\n")
        else:
            (start / path).write_bytes(content)
    report.lines.append(
        f"made the project {new.package} from the template {template}; "
        "copy .env.example to .env for your own hub's address and token."
    )
    report.data = {"package": new.package, "files": list(planned)}
    return report
