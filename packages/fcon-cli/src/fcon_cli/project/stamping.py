"""A copy of a project, stamped with a version of its own, for one try on a developer's hub (dev-loop, design decision 2).

A published version never changes, so each try is a version of its own: the project's, then
`.post<the time in UTC>`. A post-release, as a switch refuses a version older than the one on that has
never served, which `.dev` would be. The project is copied to a scratch folder and built there: its
own files and its `dist/` stay as they are.

Left out of the copy: what a template's copy leaves out, git's own folder, DuckDB files, which a
worker may hold open, and files over `LARGEST_LOOSE` bytes beside `pyproject.toml`. A path in
`pyproject.toml` that leads out of the project is made absolute, so it is still found from the copy.
"""

import os
import re
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from fcon_cli.project.findings import UsedWronglyError
from fcon_cli.project.from_template import is_left_out
from fcon_cli.project.layout import PYPROJECT, Project, as_table

type StrPath = str | os.PathLike[str]

LARGEST_LOOSE = 10_000_000  # bytes: a larger file beside pyproject.toml is data, not code
_DATA_ENDINGS = (".duckdb", ".duckdb.wal")
_BUILT = {"build", "dist"}  # what the tools build, beside pyproject.toml
_RELEASE = re.compile(r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?$")  # what a stamp replaces at a version's end
_VERSION_LINE = re.compile(r"""^(\s*version\s*=\s*)(["'])[^"']*\2""", re.MULTILINE)
_PATH = re.compile(r"""(\bpath\s*=\s*)(["'])([^"']+)\2""")
_PROJECT_TABLE = re.compile(r"^\[project\][^\n]*$", re.MULTILINE)


def stamped(version: str, now: datetime) -> str:
    """The version of one try: `version`'s release, then `.post` and the time in UTC to the second."""
    return f"{_RELEASE.sub('', version)}.post{now.astimezone(UTC):%Y%m%d%H%M%S}"


def _skipped(root: Path, folder: StrPath, names: list[str]) -> set[str]:
    """The names in `folder` that stay out of the copy."""
    at = Path(folder)
    loose = {name for name in names if at == root and _is_large(at / name)}
    code = _BUILT if at != root else set[str]()  # deeper, a folder of such a name is the project's own code
    left_out = {name for name in names if is_left_out(name)} - code
    return loose | left_out | {name for name in names if name == ".git" or name.endswith(_DATA_ENDINGS)}


def _is_large(path: Path) -> bool:
    """Whether `path` is a file of over `LARGEST_LOOSE` bytes."""
    return path.is_file() and path.stat().st_size > LARGEST_LOOSE


def _refused(why: str, fix: str) -> UsedWronglyError:
    """The refusal of a project that can't be stamped."""
    return UsedWronglyError("not-stamped", PYPROJECT, why, fix)


def _version_in(text: str) -> object:
    """The `[project]` version `text` gives, or None when it is not TOML or gives none."""
    try:
        return as_table(tomllib.loads(text).get("project")).get("version")
    except tomllib.TOMLDecodeError:
        return None


def _with_version(text: str, version: str) -> str:
    """`text`, a pyproject.toml, its `[project]` version now `version`; raises `UsedWronglyError` when it can't be set."""
    table = _PROJECT_TABLE.search(text)
    head, rest = (text[: table.end()], text[table.end() :]) if table else (text, "")
    written = head + _VERSION_LINE.sub(rf"\g<1>\g<2>{version}\g<2>", rest, count=1)
    if _version_in(written) != version:
        raise _refused(
            "the version of [project] can't be replaced for one try",
            'Write it on a line of its own under [project], such as version = "0.1.0".',
        )
    return written


def _outside(root: Path, path: str) -> str:
    """`path` as the copy can use it: absolute when it leads out of the project at `root`, else as it is."""
    found = (root / path).resolve()
    return path if found.is_relative_to(root.resolve()) else found.as_posix()


def _with_paths(text: str, root: Path) -> str:
    """`text` with each `path = "..."` that leads out of the project made absolute."""
    return _PATH.sub(lambda found: f"{found[1]}{found[2]}{_outside(root, found[3])}{found[2]}", text)


def _refuse_workspace(text: str) -> None:
    """Raises `UsedWronglyError` when a library is the project's uv workspace's: a copy out of the workspace can't find it."""
    tool = as_table(as_table(tomllib.loads(text).get("tool")).get("uv"))
    for name, source in as_table(tool.get("sources")).items():
        choices = cast(list[object], source) if isinstance(source, list) else [source]
        if any(as_table(each).get("workspace") for each in choices):
            raise _refused(
                f"{name} comes from the project's uv workspace, which one try's copy is not in",
                f'Name it by its path instead, such as {name} = {{ path = "../{name}" }} under [tool.uv.sources].',
            )


def stamped_copy(project: Project, scratch: Path, now: datetime) -> tuple[Path, str]:
    """Copies the project into `scratch`, stamped for one try; gives the copy's folder and its version.

    Raises `UsedWronglyError` when a file can't be copied, the version can't be replaced, or a library is the
    project's uv workspace's.
    """
    text = (project.root / PYPROJECT).read_text(encoding="utf-8-sig")
    _refuse_workspace(text)
    version = stamped(project.version, now)
    copy = scratch / project.package
    try:
        shutil.copytree(
            project.root,
            copy,
            ignore=lambda folder, names: _skipped(project.root, folder, names),
            ignore_dangling_symlinks=True,  # an editor's lock file is one
        )
    except (OSError, shutil.Error) as err:
        raise _refused(
            f"the project can't be copied for one try: {err}", "Close what holds the file, then try again."
        ) from None
    (copy / PYPROJECT).write_text(_with_version(_with_paths(text, project.root), version), encoding="utf-8")
    return copy, version
