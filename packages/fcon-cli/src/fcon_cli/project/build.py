"""`fcon build`: the check, then the package file, the wheel and the catalog file in `dist/` (design decision 8; #65).

A check with an error builds nothing. Otherwise `uv build --wheel` builds the wheel from the
project's `pyproject.toml`; `uv lock` and `uv export --format pylock.toml` pin every library the
package uses but the product's own (`PRODUCT_PACKAGES` and what only they need), and the flow library's `fcon_sdk.package_file` reads that lock (each library needs
a Linux wheel for both processor families) and writes `dist/<package>-<version>.fcon`, the file
`fcon publish` sends; with `--bundle` it carries the libraries' wheels too (`bundle`). The catalog file `dist/<package>-<version>.catalog.json` is still written,
for `fcon catalog record`. Everything is made in a scratch folder and moved into `dist/` only when
all of it succeeded, so a build that fails leaves `dist/` as it was. Signing is #69's.
"""

import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from fcon_cli.problems import Level
from fcon_cli.project.bundle import BundleError, Download, download_libraries, fetch_wheel
from fcon_cli.project.check import check_into
from fcon_cli.project.findings import Finding, Report
from fcon_cli.project.layout import PYPROJECT, Project, as_table
from fcon_sdk import CONTRACT, Declarations, catalog_definitions, write_catalog
from fcon_sdk.package_file import LOCK, SUFFIX, Manifest, PackageFileError, parse_lock, write_package_file

type Runner = Callable[..., subprocess.CompletedProcess[str]]

LAST_LINES = 5  # of uv's output, when the build fails
# The product's own packages, and the libraries only they need, are pruned: a worker's host runs on the
# product's Python, which has them, so a publish neither fetches nor carries them (pyarrow alone is ~85 MB).
# Never in colour: with FORCE_COLOR set (as in CI), uv colours the lock's comment lines, which is not TOML.
PRODUCT_PACKAGES = ("fcon-sdk", "fcon-cli")
EXPORT = (
    "export",
    "--color",
    "never",
    "--format",
    "pylock.toml",
    "--no-dev",
    "--no-emit-project",
    "--frozen",
    *(option for package in PRODUCT_PACKAGES for option in ("--prune", package)),
)


class _NotBuilt(Exception):
    """A step of the build failed: `finding` says which and what to do."""

    def __init__(self, finding: Finding) -> None:
        super().__init__(finding.message)
        self.finding = finding


@dataclass(frozen=True)
class _Steps:
    """What every step of one build needs: the project, uv's path, the runner, the scratch folder, and how to bundle.

    `download` fetches a library's wheel when `bundle` is set.
    """

    project: Project
    uv: str
    runner: Runner
    scratch: Path
    bundle: bool
    download: Download

    def run_uv(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """Runs uv with `arguments` in the project's folder, its output captured."""
        return self.runner(
            [self.uv, *arguments], cwd=self.project.root, capture_output=True, text=True, check=False
        )  # uv, found on the path, with our own arguments


def _last_lines(done: subprocess.CompletedProcess[str]) -> str:
    """The last lines uv printed, on one line."""
    return " / ".join((done.stdout + done.stderr).strip().splitlines()[-LAST_LINES:])


def _uv() -> str:
    """The path of uv; raises `_NotBuilt` when uv is not installed."""
    uv = shutil.which("uv")
    if uv is None:
        raise _NotBuilt(
            Finding(
                Level.ERROR,
                "uv-missing",
                "fcon build",
                "uv is not installed, and it builds the package",
                "Install uv (docs.astral.sh/uv), then build again.",
            )
        )
    return uv


def _wheel(steps: _Steps) -> Path:
    """Builds the package's wheel into the scratch folder and gives its path; raises `_NotBuilt` when uv can't."""
    done = steps.run_uv("build", "--wheel", "--out-dir", str(steps.scratch))
    if done.returncode != 0:
        raise _NotBuilt(
            Finding(
                Level.ERROR,
                "build-failed",
                PYPROJECT,
                f"uv could not build the package: {_last_lines(done)}",
                "Correct pyproject.toml, or what uv names, then build again.",
            )
        )
    project = steps.project
    wheels = sorted(steps.scratch.glob(f"{project.module}-{project.version}-*.whl"))
    if not wheels:  # uv names the wheel by the normalised version (PEP 440), which may differ from the text
        raise _NotBuilt(
            Finding(
                Level.ERROR,
                "build-failed",
                PYPROJECT,
                f"uv built no wheel named {project.module}-{project.version}-*.whl",
                'Write the version as Python normalises it, such as "1.0b1" for "1.0-beta".',
            )
        )
    return wheels[0]


def _lock(steps: _Steps) -> str:
    """The project's lock as `pylock.toml` text: `uv lock`, then `uv export`; raises `_NotBuilt` when uv can't."""
    locked = steps.run_uv("lock")
    exported = steps.run_uv(*EXPORT) if locked.returncode == 0 else locked
    if exported.returncode != 0:
        raise _NotBuilt(
            Finding(
                Level.ERROR,
                "lock-failed",
                PYPROJECT,
                f"uv could not lock the package's libraries: {_last_lines(exported)}",
                "Correct the dependencies in pyproject.toml, or what uv names, then build again.",
            )
        )
    return exported.stdout


def _refused(err: PackageFileError, package_file: str) -> _NotBuilt:
    """The build's failure for a package file the flow library refuses to write, with its problem and fix."""
    where = PYPROJECT if err.check == "description" else package_file
    return _NotBuilt(Finding(Level.ERROR, "package-file-refused", where, err.problem, err.fix))


def _summary(project: Project) -> str:
    """The package's summary, `[project] description` in pyproject.toml; raises `_NotBuilt` when it gives none."""
    pyproject = tomllib.loads((project.root / PYPROJECT).read_text(encoding="utf-8"))  # the check has read it
    description = as_table(pyproject.get("project")).get("description")
    if isinstance(description, str) and description.strip():
        return description
    raise _NotBuilt(
        Finding(
            Level.ERROR,
            "package-file-refused",
            PYPROJECT,
            f"{PYPROJECT} gives no description, which the package file carries as its summary",
            'Add a line under [project], such as description = "Orders from the shop to the warehouse."',
        )
    )


def _bundled(steps: _Steps, lock: str) -> list[Path]:
    """The libraries' wheels to put in the file: none, or with `--bundle` each one downloaded and checked.

    Raises `_NotBuilt` for a lock the flow library refuses, or a wheel that can't be bundled.
    """
    try:
        libraries = parse_lock(lock)
    except PackageFileError as err:
        raise _NotBuilt(Finding(Level.ERROR, "lock-refused", LOCK, err.problem, err.fix)) from None
    if not steps.bundle:
        return []
    folder = steps.scratch / "libraries"
    folder.mkdir()
    try:
        return download_libraries(libraries, folder, steps.download)
    except BundleError as err:
        raise _NotBuilt(Finding(Level.ERROR, "bundle-failed", f"library {err.library}", err.problem, err.fix)) from None


def _package_file(steps: _Steps, declared: Declarations, wheel: Path) -> tuple[Path, str]:
    """Writes the package file into the scratch folder: its path and checksum; raises `_NotBuilt` for a refusal."""
    project = steps.project
    path = steps.scratch / f"{project.package}-{project.version}{SUFFIX}"
    manifest = Manifest(
        package=project.package,
        version=project.version,
        summary=_summary(project),
        contract=cast(int, project.project_file.get("contract", CONTRACT)),  # the check found it supported
        wheel=wheel.name,
        bundled=steps.bundle,
        catalog=catalog_definitions(declared, package=project.package, version=project.version),
    )
    lock = _lock(steps)
    libraries = _bundled(steps, lock)
    try:
        return path, write_package_file(path, manifest, lock, wheel, libraries)
    except PackageFileError as err:
        raise _refused(err, f"dist/{path.name}") from None


def _into_dist(project: Project, declared: Declarations, made: list[Path]) -> list[str]:
    """Moves the files `made` into `dist/`, writes the catalog file there, and gives their paths from the project."""
    dist = project.root / "dist"
    dist.mkdir(exist_ok=True)
    catalog = dist / f"{project.package}-{project.version}.catalog.json"
    write_catalog(catalog, declared, package=project.package, version=project.version)
    moved = [Path(shutil.move(each, dist / each.name)) for each in made]
    return [each.relative_to(project.root).as_posix() for each in (moved[0], catalog, *moved[1:])]


def build(
    start: Path, runner: Runner = subprocess.run, *, bundle: bool = False, download: Download = fetch_wheel
) -> Report:
    """`fcon build`: checks the project found from `start`, then builds its wheel, catalog file and package file.

    With `bundle`, the package file carries every library's Linux wheels, fetched with `download`.
    Raises `UsedWronglyError` when there is no project here.
    """
    report = Report("build")
    report.data = {"files": []}
    project, declared = check_into(report, start)
    if not report.ok or declared is None:
        report.closing = "nothing was built: the check fails."
        return report
    try:
        with tempfile.TemporaryDirectory(prefix="fcon-build-") as scratch:
            steps = _Steps(project, _uv(), runner, Path(scratch), bundle, download)
            wheel = _wheel(steps)
            package_file, checksum = _package_file(steps, declared, wheel)
            files = _into_dist(project, declared, [wheel, package_file])
    except _NotBuilt as failed:
        report.add(failed.finding)
        report.closing = "nothing was built."
        return report
    report.data = {"files": files, "package_file": files[-1], "checksum": checksum}
    report.closing = f"built {project.package} {project.version}, checksum {checksum}: {', '.join(files)}."
    return report
