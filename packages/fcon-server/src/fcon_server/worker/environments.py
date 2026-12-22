"""A package version's environment on a worker: its wheels unpacked into one folder of the cache (package-install, decision 1).

`build_environment` reads the version's package file and each library wheel it links from the
registry (any `FileSource`: the registry's storage in the worker), checks each file's SHA-256
again as it reads it, takes the project's wheel out of the package file and, for each library,
the wheel this machine loads (`wheel_for`), and unpacks them into `<cache>/<checksum>/site` as
`pip install --target` would (`place_of`): no member may leave the folder, and the folder holds
at most `MOST_FILES` files and `MOST_BYTES` bytes. It is built in a temporary folder of the cache
and renamed into place; when another worker's rename came first, that folder is used. The
load check, and later a host (#68), runs with `site` on its path. Never imports package code.
"""

import hashlib
import logging
import platform
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from fcon_sdk.package_file import PackageFileError, check_central_directory, read_lock, read_manifest
from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.registry.storage import NotStoredError

log = logging.getLogger("fcon.worker")

SITE = "site"  # the folder a version's code is imported from
USED = "used"  # a file whose time is when the environment was last built or used (the cache's clean-up)
READABLE = 0o755  # an environment: read by every host, written by the worker alone
BUILDING = ".building-"  # a temporary folder of the cache, renamed into place once built
MOST_FILES = 100_000  # files of one environment (design decision 1)
MOST_BYTES = 4 << 30  # bytes of one environment, unpacked: 4 GB (design decision 1)
_COPY_BYTES = 1 << 20
_PROCESSORS = {"amd64": "x86_64", "arm64": "aarch64"}  # other systems' names for the same processors
_LINUX = re.compile(r"(many|musl)linux(?:1|2010|2014|_[0-9]+_[0-9]+)_(x86_64|aarch64)")
_DRIVE = re.compile(r"[A-Za-z]:")
_INSTALLED_FROM_DATA = ("purelib", "platlib")  # a wheel's `.data` folders that go into the folder itself
# What zipfile raises for a wheel it can't read, named one by one (ruff BLE); a full disk is not one.
_NOT_A_WHEEL = (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)
_RENAME_THE_VERSION = "Publish the version again under a new number, then install that."


@dataclass(frozen=True)
class Machine:
    """The worker's machine, as a wheel's platform tag names it: its processor and its C library ("glibc" or "musl")."""

    processor: str
    libc: str


def this_machine() -> Machine:
    """The machine this worker runs on."""
    processor = platform.machine().lower()
    libc = "glibc" if platform.libc_ver()[0] == "glibc" else "musl"
    return Machine(_PROCESSORS.get(processor, processor), libc)


@dataclass(frozen=True)
class LibraryWheel:
    """A library wheel the version links in the registry: the lock's name and version, its file name and SHA-256."""

    name: str
    version: str
    filename: str
    sha256: str


@dataclass(frozen=True)
class VersionFiles:
    """What a version's environment is built from: its package file's checksum and the library wheels it links."""

    package: str
    version: str
    checksum: str
    libraries: tuple[LibraryWheel, ...]


class FileSource(Protocol):
    """Where the registry's files are read from, by SHA-256 (`RegistryStorage.read`)."""

    def read(self, sha256: str) -> Iterator[bytes]:
        """The file's bytes, chunk by chunk; raises `NotStoredError` when there is none."""
        ...


def _refused(problem: str, fix: str = _RENAME_THE_VERSION) -> InstallRefusedError:
    """The environment's refusal."""
    return InstallRefusedError("environment", problem, fix)


def _fit(filename: str, machine: Machine) -> int:
    """How well the wheel `filename` fits `machine`: 2 built for it, 1 for any platform, 0 not loadable."""
    best = 0
    for tag in filename.removesuffix(".whl").split("-")[-1].split("."):
        if tag == "any":
            best = max(best, 1)
        elif (linux := _LINUX.fullmatch(tag)) and linux[2] == machine.processor:
            best = 2 if (linux[1] == "many") == (machine.libc == "glibc") else best
    return best


def wheel_for(filenames: Sequence[str], machine: Machine) -> str | None:
    """The wheel of a library this machine loads: one built for it before one for any platform; None when none fits.

    The lock holds only wheels CPython 3.14 loads (`fcon_sdk.package_file`), so only the platform is read.
    """
    fitting = [(-_fit(name, machine), name) for name in filenames if _fit(name, machine)]
    return min(fitting)[1] if fitting else None


def place_of(name: str) -> str | None:
    """Where a wheel's member goes in the folder, as an install into a folder puts it; None for one left out.

    A `<name>.data/purelib` or `platlib` member goes to the folder's root; the other `.data`
    folders (scripts, headers, data) are left out. Raises `InstallRefusedError` for a member that
    would leave the folder: an absolute path, a drive, a backslash or `..`.
    """
    parts = PurePosixPath(name).parts
    if "\\" in name or name.startswith("/") or _DRIVE.match(name) or ".." in parts or not parts:
        raise _refused(f"the wheel's member {name} leaves the environment's folder")
    if parts[0].endswith(".data"):
        if len(parts) >= 3 and parts[1] in _INSTALLED_FROM_DATA:
            return "/".join(parts[2:])
        return None
    return "/".join(parts)


class _Budget:
    """What one environment may still hold: its files and bytes, counted as they are unpacked."""

    def __init__(self, files: VersionFiles) -> None:
        self._named = f"the environment of {files.package} {files.version}"
        self.files = 0
        self.bytes = 0

    def add_file(self) -> None:
        """Counts one more file; refuses one past `MOST_FILES`."""
        self.files += 1
        if self.files > MOST_FILES:
            raise _refused(f"{self._named} would hold more than {MOST_FILES} files")

    def add_bytes(self, count: int) -> None:
        """Counts `count` more bytes; refuses past `MOST_BYTES`."""
        self.bytes += count
        if self.bytes > MOST_BYTES:
            raise _refused(f"{self._named} would hold more than {MOST_BYTES} bytes")


def _fetch(source: FileSource, sha256: str, target: Path, what: str) -> None:
    """Writes the registry's file `sha256` to `target`, hashing it; refuses one missing or not matching its SHA-256."""
    digest = hashlib.sha256()
    try:
        with target.open("wb") as out:
            for chunk in source.read(sha256):
                digest.update(chunk)
                out.write(chunk)
    except NotStoredError:
        raise _refused(f"the registry holds no file of {what}") from None
    if digest.hexdigest() != sha256:
        raise _refused(f"{what} read from the registry does not match its SHA-256")


def _unpack(wheel: Path, site: Path, budget: _Budget, what: str) -> None:
    """Unpacks the wheel at `wheel` into `site`, each member to its place, within `budget`; refuses one not a wheel."""
    try:
        with zipfile.ZipFile(wheel) as archive:
            for info in archive.infolist():
                place = None if info.is_dir() else place_of(info.filename)
                if place is None:
                    continue
                budget.add_file()
                target = site / place
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as member, target.open("wb") as out:
                    while chunk := member.read(_COPY_BYTES):
                        budget.add_bytes(len(chunk))
                        out.write(chunk)
    except _NOT_A_WHEEL:
        raise _refused(f"{what} is not a wheel that can be read") from None


def _project_wheel(
    package_file: Path, downloads: Path, budget: _Budget, machine: Machine, what: str
) -> tuple[Path, set[tuple[str, str]]]:
    """The project's wheel taken out of the package file, into `downloads`, within `budget`; refuses a file with none.

    Also gives the libraries (name, version) its lock pins for other processor families only, which
    this worker leaves out: a lock can pin a library, or a version of one, for one family alone. The wheel is counted as it is copied, so a highly
    compressed one can't fill the disk before `_unpack` counts it.
    """
    try:
        with package_file.open("rb") as opened:
            check_central_directory(opened)
            with zipfile.ZipFile(opened) as archive:
                name = read_manifest(archive).wheel
                elsewhere = {
                    (each.name, each.version) for each in read_lock(archive) if machine.processor not in each.processors
                }
                target = downloads / name
                with archive.open(name) as member, target.open("wb") as out:
                    while chunk := member.read(_COPY_BYTES):
                        budget.add_bytes(len(chunk))
                        out.write(chunk)
    except PackageFileError as err:
        raise _refused(f"the package file of {what}: {err.problem}") from None
    except (KeyError, *_NOT_A_WHEEL):
        raise _refused(f"the package file of {what} holds no wheel that can be read") from None
    return target, elsewhere


def _build(folder: Path, files: VersionFiles, source: FileSource, machine: Machine) -> None:
    """Builds the environment in `folder`: its `site`, from the package file and the wheels this machine loads."""
    downloads, site = folder / "files", folder / SITE
    downloads.mkdir()
    site.mkdir()
    budget = _Budget(files)
    what = f"{files.package} {files.version}"
    package_file = downloads / "package.fcon"
    _fetch(source, files.checksum, package_file, what)
    project_wheel, elsewhere = _project_wheel(package_file, downloads, budget, machine, what)
    _unpack(project_wheel, site, budget, f"the wheel of {what}")
    by_library: dict[tuple[str, str], list[LibraryWheel]] = {}
    for wheel in files.libraries:
        if (wheel.name, wheel.version) not in elsewhere:
            by_library.setdefault((wheel.name, wheel.version), []).append(wheel)
    for (name, version), wheels in by_library.items():
        chosen = wheel_for([each.filename for each in wheels], machine)
        if chosen is None:
            raise _refused(
                f"no wheel of {name} {version} runs on this worker ({machine.processor}, {machine.libc})",
                f"Lock a version of {name} with a wheel for Linux on {machine.processor}, then publish again.",
            )
        wheel = next(each for each in wheels if each.filename == chosen)
        library_what = f"{wheel.filename} of {name} {version}"
        _fetch(source, wheel.sha256, downloads / wheel.filename, library_what)
        _unpack(downloads / wheel.filename, site, budget, library_what)
    shutil.rmtree(downloads)
    (folder / USED).touch()


def mark_used(environment: Path) -> None:
    """Notes that the environment `<cache>/<checksum>` was used now, so the cache keeps it a while longer."""
    (environment / USED).touch()


def build_environment(cache: Path, files: VersionFiles, source: FileSource, machine: Machine) -> Path:
    """The version's `site` folder in `cache`, built from the registry unless it is there already.

    Raises `InstallRefusedError` ("environment") for a file missing or not matching its SHA-256,
    a library with no wheel for `machine`, a wheel that can't be read or would leave the folder,
    or an environment past its caps; nothing of it is left in the cache.
    """
    final = cache / files.checksum
    if (final / SITE).is_dir():
        mark_used(final)
        return final / SITE
    cache.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    building = Path(tempfile.mkdtemp(prefix=BUILDING, dir=cache))
    try:
        _build(building, files, source, machine)
        building.chmod(READABLE)  # mkdtemp's folder is the worker's alone; every host reads it (host-isolation)
        try:
            building.rename(final)
        except OSError:
            if not (final / SITE).is_dir():  # not another worker's rename: a real failure
                raise
            mark_used(final)  # another worker's, built from the same files
    finally:
        shutil.rmtree(building, ignore_errors=True)
    log.info(
        "built the environment of %s %s (%s) in %.1f s",
        files.package,
        files.version,
        files.checksum,
        time.monotonic() - started,
    )
    return final / SITE
