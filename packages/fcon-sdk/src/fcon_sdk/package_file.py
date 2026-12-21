"""The package file, `<package>-<version>.fcon`: writing it and reading its parts back (#65; design decision 1; ADR 0044).

A zip archive holding `manifest.json` (what the package is, with its catalog), `pylock.toml`
(every library pinned with its hashes, as `uv export --format pylock.toml` writes it), the
project's wheel at the root and, when bundled, the libraries' wheels under `libraries/`. Its
checksum is the SHA-256 of the whole file. `fcon build` writes it; the server reads the manifest
and the lock of a file someone sent, so every read here is capped and nothing is extracted, and
`check_central_directory` reads the zip's end record before `zipfile` reads its directory whole.
The flow library never imports the server or the command line (convention 6).
"""

import hashlib
import io
import json
import re
import struct
import tomllib
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast
from urllib.parse import unquote, urlsplit

from packaging.markers import InvalidMarker, Marker

SUFFIX = ".fcon"
MANIFEST = "manifest.json"
LOCK = "pylock.toml"
LIBRARIES = "libraries/"
FORMAT = 1  # the manifest's own format; a reader refuses another
MOST_ENTRIES = 1000  # members of one file (design decision 1)
MOST_SMALL_FILE = 1_000_000  # bytes: the cap for manifest.json and pylock.toml (design decision 1)
MOST_DIRECTORY_BYTES = 300_000  # bytes: the zip's central directory; 1000 entries with long names fit

_READ_CHUNK = 1 << 20  # bytes hashed at a time
_PACKAGE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_LONGEST_VERSION = 64
# PEP 440's public version: [N!]N(.N)*[{a|b|rc}N][.postN][.devN], as Python normalises it.
_VERSION = re.compile(r"([0-9]+!)?[0-9]+(\.[0-9]+)*((a|b|rc)[0-9]+)?(\.post[0-9]+)?(\.dev[0-9]+)?")
_WHEEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+!-]*\.whl")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PROJECT_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?")  # PEP 508: an index's page is named by it
THE_FLOW_LIBRARY = "fcon-sdk"  # the contract version covers it, so the lock's copy is never fetched
X86_64, AARCH64 = "x86_64", "aarch64"
_PROCESSORS = {X86_64: "x86-64", AARCH64: "ARM"}
_LINUX_PLATFORM = re.compile(r"(?:many|musl)linux(?:1|2010|2014|_[0-9]+_[0-9]+)_(x86_64|aarch64)")
_CPYTHON_3 = re.compile(r"cp3([0-9]+)")
_WORKER_MINOR = 14  # the workers run CPython 3.14 (AGENTS.md, Stack)
_REBUILD = "Build the package file again with fcon build."
_CORRECT_PYPROJECT = "Correct the package's pyproject.toml, then build the package file again with fcon build."

# The zip's end records (APPNOTE 4.3.14 to 4.3.16), as `zipfile` reads them.
_END = struct.Struct("<4s4H2LH")
_END_SIGNATURE = b"PK\x05\x06"
_MOST_COMMENT = 0xFFFF
_ZIP64_LOCATOR = struct.Struct("<4sLQL")
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_END = struct.Struct("<4sQ2H2L4Q")
_ZIP64_END_SIGNATURE = b"PK\x06\x06"

type Check = Literal["size", "checksum", "description", "contract", "lock", "file"]


class PackageFileError(Exception):
    """A package file refused: which check refused it (`check`), what is wrong (`problem`) and what to do (`fix`).

    The checks are the publish's, in its order: size, checksum, description, contract, lock;
    `file` is a file that is not a package file this library can read.
    """

    def __init__(self, check: Check, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.check: Check = check
        self.problem = problem
        self.fix = fix


@dataclass(frozen=True)
class Manifest:
    """What a package file says it holds: the package, its version and summary, its contract, its wheel, and its catalog.

    `bundled` says whether the libraries travel in the file; `catalog` is the catalog object
    exactly as `write_catalog` writes it.
    """

    package: str
    version: str
    summary: str
    contract: int
    wheel: str
    bundled: bool
    catalog: dict[str, object]


@dataclass(frozen=True)
class LockedWheel:
    """One wheel of a library, as the lock pins it: its file name and SHA-256, and its address and size when given.

    The address is only for the developer's `fcon build --bundle`; the server ignores it.
    """

    filename: str
    sha256: str
    url: str | None
    size: int | None


@dataclass(frozen=True)
class LockedLibrary:
    """A library the package uses, at the one version the lock pins, with only the wheels a Linux worker can use."""

    name: str
    version: str
    wheels: tuple[LockedWheel, ...]
    # The processor families whose workers install it: those its lock's condition (marker) holds for.
    processors: frozenset[str] = frozenset({X86_64, AARCH64})


def _refused_description(problem: str) -> PackageFileError:
    """The refusal of a manifest that does not describe its package."""
    return PackageFileError("description", problem, _CORRECT_PYPROJECT)


def _check_description(manifest: Manifest) -> None:
    """Refuses a manifest whose package, version, summary or wheel name a registry could not keep."""
    for field, said in (("package name", manifest.package), ("version", manifest.version)):
        if not said:
            raise _refused_description(f"the manifest gives no {field}")
    if not manifest.summary.strip():
        raise _refused_description("the manifest gives no summary")
    if not _PACKAGE_NAME.fullmatch(manifest.package):
        raise _refused_description(f"the package name {manifest.package} is not lower-case letters, digits and -")
    if len(manifest.version) > _LONGEST_VERSION:
        raise _refused_description(f"the version is longer than {_LONGEST_VERSION} characters")
    if not _VERSION.fullmatch(manifest.version):
        raise _refused_description(f"the version {manifest.version} is not a version Python accepts (PEP 440)")


def _text(fields: dict[str, object], name: str) -> str:
    """The text field `name`, or "" when it is missing or not text."""
    value = fields.get(name)
    return value if isinstance(value, str) else ""


def _manifest_of(fields: dict[str, object]) -> Manifest:
    """The manifest the JSON object `fields` describes; raises `PackageFileError` ("description") when it can't be one."""
    wheel, contract, bundled, catalog = (fields.get(name) for name in ("wheel", "contract", "bundled", "catalog"))
    if not isinstance(wheel, str) or not _WHEEL_NAME.fullmatch(wheel):
        raise _refused_description(f"the wheel's name {wheel} is not a plain file name ending .whl")
    if not isinstance(contract, int) or isinstance(contract, bool):
        raise _refused_description("the manifest gives no contract version as a whole number")
    if not isinstance(bundled, bool):
        raise _refused_description("the manifest does not say, true or false, whether the libraries are bundled")
    if not isinstance(catalog, dict):
        raise _refused_description("the manifest gives no catalog as a JSON object")
    manifest = Manifest(
        package=_text(fields, "package"),
        version=_text(fields, "version"),
        summary=_text(fields, "summary"),
        contract=contract,
        wheel=wheel,
        bundled=bundled,
        catalog=cast(dict[str, object], catalog),
    )
    _check_description(manifest)
    return manifest


def _too_large(name: str, check: Check) -> PackageFileError:
    """The refusal of a member over `MOST_SMALL_FILE` bytes."""
    return PackageFileError(check, f"{name} is larger than {MOST_SMALL_FILE:,} bytes", _REBUILD)


def _small_member(archive: zipfile.ZipFile, name: str, check: Check) -> bytes:
    """The bytes of the member `name`, read no further than the cap whatever size the zip declares.

    Raises `PackageFileError` with `check` when the member is missing, over the cap or damaged.
    """
    try:
        with archive.open(name) as member:
            content = member.read(MOST_SMALL_FILE + 1)
    except KeyError:
        raise PackageFileError(check, f"the package file holds no {name}", _REBUILD) from None
    # An encrypted member raises RuntimeError, an unknown compression NotImplementedError.
    except zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, NotImplementedError:
        raise PackageFileError(check, f"the package file's {name} is damaged", _REBUILD) from None
    if len(content) > MOST_SMALL_FILE:
        raise _too_large(name, check)
    return content


def _fields(content: bytes) -> dict[str, object]:
    """The manifest's JSON object; raises `PackageFileError` ("file") for text that is not one, or of another format."""
    try:
        fields: object = json.loads(content.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        raise PackageFileError("file", f"{MANIFEST} is not JSON", _REBUILD) from None
    if not isinstance(fields, dict):
        raise PackageFileError("file", f"{MANIFEST} is not a JSON object", _REBUILD)
    found = cast(dict[str, object], fields)
    if found.get("format") != FORMAT:
        raise PackageFileError(
            "file",
            f"the package file is of format {found.get('format')}, and this flow library reads format {FORMAT}",
            "Build the package file with the fcon command of the server's version, or upgrade the server.",
        )
    return found


def read_manifest(archive: zipfile.ZipFile) -> Manifest:
    """The manifest of the package file `archive`.

    Raises `PackageFileError`: "file" for more than `MOST_ENTRIES` members, a missing, oversized,
    damaged or non-JSON manifest, or another format; "description" for a package name, version,
    summary, wheel name, contract or catalog a registry could not keep.
    """
    if len(archive.infolist()) > MOST_ENTRIES:
        raise PackageFileError("file", f"the package file holds more than {MOST_ENTRIES} entries", _REBUILD)
    return _manifest_of(_fields(_small_member(archive, MANIFEST, "file")))


class SeekableFile(Protocol):
    """A binary file read anywhere: one open on disk, or a file the registry keeps."""

    def seek(self, offset: int, whence: int = io.SEEK_SET, /) -> int:
        """Moves to `offset` from where `whence` says; gives the new place."""
        ...

    def read(self, size: int = -1, /) -> bytes | None:
        """At most `size` bytes from the current place."""
        ...


def _read_at(file: SeekableFile, place: int, size: int) -> bytes:
    """At most `size` bytes of `file` from `place`."""
    file.seek(place)
    return file.read(size) or b""


def _end_record(file: SeekableFile) -> tuple[int, int, int] | None:
    """Where the zip's end record is, and the entries and directory bytes it declares; None when there is none.

    Found as `zipfile` finds it: at the very end when the zip has no comment, else the last
    signature in the end's last 64 kB.
    """
    size = file.seek(0, io.SEEK_END)
    start = max(size - _END.size - _MOST_COMMENT, 0)
    tail = _read_at(file, start, size - start)
    last = tail[-_END.size :]
    if len(last) == _END.size and last.startswith(_END_SIGNATURE) and last.endswith(b"\x00\x00"):
        found = len(tail) - _END.size
    else:
        found = tail.rfind(_END_SIGNATURE)
    record = tail[found : found + _END.size] if found >= 0 else b""
    if len(record) != _END.size:
        return None
    fields = _END.unpack(record)
    return start + found, fields[4], fields[5]


def _zip64_record(file: SeekableFile, end_at: int) -> tuple[int, int] | None:
    """The entries and directory bytes a Zip64 end record declares, found as `zipfile` finds it; None without one.

    The locator sits just before the end record at `end_at`; the record is where it points, or
    just before it when other bytes come first in the file.
    """
    locator_at = end_at - _ZIP64_LOCATOR.size
    if locator_at < 0:
        return None
    locator = _read_at(file, locator_at, _ZIP64_LOCATOR.size)
    if len(locator) != _ZIP64_LOCATOR.size or not locator.startswith(_ZIP64_LOCATOR_SIGNATURE):
        return None
    for place in (_ZIP64_LOCATOR.unpack(locator)[2], locator_at - _ZIP64_END.size):
        record = _read_at(file, place, _ZIP64_END.size) if 0 <= place <= locator_at else b""
        if len(record) == _ZIP64_END.size and record.startswith(_ZIP64_END_SIGNATURE):
            fields = _ZIP64_END.unpack(record)
            return fields[7], fields[8]
    return None


def check_central_directory(file: SeekableFile) -> None:
    """Refuses ("file") a zip declaring more than `MOST_ENTRIES` entries or a directory over `MOST_DIRECTORY_BYTES`.

    Call it before `zipfile.ZipFile`, which reads the whole directory into memory, an object per
    entry, before anything can count them. It reads only the end records, and takes the Zip64
    one's values when there is one, as `zipfile` does. A file with no end record passes: `zipfile`
    refuses it as no zip.
    """
    end = _end_record(file)
    if end is None:
        return
    end_at, entries, directory_bytes = end
    if zip64 := _zip64_record(file, end_at):  # zipfile takes its values over the end record's, often 0xFFFF
        entries, directory_bytes = zip64
    if entries > MOST_ENTRIES:
        raise PackageFileError("file", f"the package file holds more than {MOST_ENTRIES} entries", _REBUILD)
    if directory_bytes > MOST_DIRECTORY_BYTES:
        raise PackageFileError(
            "file", f"the package file's list of entries is larger than {MOST_DIRECTORY_BYTES:,} bytes", _REBUILD
        )


def _runs_on_cpython_3_14(python: str, abi: str) -> bool:
    """Whether a wheel tagged `python` and `abi` loads in the workers' CPython 3.14: py3, cp314, or an older abi3."""
    if python == "py3":
        return abi == "none"
    minor = _CPYTHON_3.fullmatch(python)
    if minor is None:
        return False
    if int(minor[1]) == _WORKER_MINOR and abi in ("cp314", "none"):
        return True
    return abi == "abi3" and int(minor[1]) <= _WORKER_MINOR


def _processors(filename: str) -> set[str]:
    """The Linux processor families a worker can use the wheel `filename` on: an `any` wheel serves both; none for another system."""
    tags = filename.removesuffix(".whl").split("-")
    if len(tags) not in (5, 6):  # name-version[-build]-python-abi-platform
        return set()
    pythons, abis, platforms = (each.split(".") for each in tags[-3:])
    if not any(_runs_on_cpython_3_14(python, abi) for python in pythons for abi in abis):
        return set()
    found: set[str] = set()
    for platform in platforms:
        if platform == "any":
            found |= {X86_64, AARCH64}
        elif linux := _LINUX_PLATFORM.fullmatch(platform):
            found.add(linux[1])
    return found


def _refused_lock(problem: str, fix: str = _REBUILD) -> PackageFileError:
    """The refusal of a lock that does not pin every library."""
    return PackageFileError("lock", problem, fix)


def _tables(value: object) -> list[dict[str, object]]:
    """`value` as a list of TOML tables; raises `PackageFileError` ("lock") when it is not one."""
    if not isinstance(value, list) or not all(isinstance(each, dict) for each in cast(list[object], value)):
        raise _refused_lock(f"{LOCK} does not list its packages")
    return cast(list[dict[str, object]], value)


def _filename(entry: dict[str, object]) -> str:
    """A wheel's file name: its `name`, else the last part of its address or path; "" when it gives none."""
    for given in (entry.get("name"), entry.get("url"), entry.get("path")):
        if isinstance(given, str):
            return unquote(urlsplit(given).path.rsplit("/", 1)[-1])
    return ""


def _locked_wheel(library: str, entry: dict[str, object]) -> LockedWheel:
    """The wheel `entry` of `library`; raises `PackageFileError` ("lock") without a plain file name or a SHA-256."""
    filename = _filename(entry)
    if not _WHEEL_NAME.fullmatch(filename):
        raise _refused_lock(f"the lock gives no plain file name ending .whl for a wheel of the library {library}")
    hashes = entry.get("hashes")
    sha256 = cast(dict[str, object], hashes).get("sha256") if isinstance(hashes, dict) else None
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise _refused_lock(f"the lock gives no SHA-256 hash for {filename} of the library {library}")
    url, size = entry.get("url"), entry.get("size")
    return LockedWheel(
        filename,
        sha256,
        url if isinstance(url, str) else None,
        size if isinstance(size, int) and not isinstance(size, bool) else None,
    )


def _linux_environment(processor: str) -> dict[str, str]:
    """The values a lock's condition (PEP 508 marker) reads on a worker: Linux, CPython 3.14, `processor`."""
    return {
        "os_name": "posix",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": processor,
        "platform_python_implementation": "CPython",
        "implementation_name": "cpython",
        "python_version": f"3.{_WORKER_MINOR}",
        "python_full_version": f"3.{_WORKER_MINOR}.0",
        "implementation_version": f"3.{_WORKER_MINOR}.0",
    }


def _applies_to(name: str, package: dict[str, object]) -> frozenset[str]:
    """The processor families whose Linux workers need the lock's `package`: both without a condition.

    Raises `PackageFileError` ("lock") for a condition that is not a PEP 508 marker.
    """
    marker = package.get("marker")
    if marker is None:
        return frozenset({X86_64, AARCH64})
    try:
        parsed = Marker(str(marker))
    except InvalidMarker:
        raise _refused_lock(f"the lock's condition for the library {name} cannot be read: {marker}") from None
    return frozenset(each for each in (X86_64, AARCH64) if parsed.evaluate(_linux_environment(each)))


def _locked_library(package: dict[str, object]) -> LockedLibrary | None:
    """The library `package` pins, with its Linux wheels; None when no Linux worker needs it.

    Raises `PackageFileError` ("lock") for a name that is not a PEP 508 project name, no version,
    a condition that can't be read, or no wheel for a processor family its condition holds for.
    """
    name, version = package.get("name"), package.get("version")
    if not isinstance(name, str) or not name:
        raise _refused_lock("the lock names no library for one of its packages")
    if not _PROJECT_NAME.fullmatch(name):
        raise _refused_lock(f"the lock names a library {name}, which is not a Python project's name (PEP 508)")
    if not isinstance(version, str) or not version:
        raise _refused_lock(f"the lock gives no version for the library {name}")
    applies = _applies_to(name, package)
    if not applies:
        return None  # for another system only, such as Windows
    usable: list[LockedWheel] = []
    served: set[str] = set()
    for entry in _tables(package.get("wheels", [])):
        wheel = _locked_wheel(name, entry)
        if processors := _processors(wheel.filename) & applies:
            usable.append(wheel)
            served |= processors
    for processor in sorted(applies, key=(X86_64, AARCH64).index):
        if processor not in served:
            raise _refused_lock(
                f"the library {name} {version} has no ready-made build for Linux on "
                f"{_PROCESSORS[processor]} processors ({processor})",
                f"Choose a version of {name} that has one, or another library, then build again.",
            )
    return LockedLibrary(name, version, tuple(usable), applies)


def _is_fetched(package: dict[str, object]) -> bool:
    """Whether a lock's package is a library to fetch: not the flow library, nor a project on the developer's disk."""
    return package.get("name") != THE_FLOW_LIBRARY and "directory" not in package


def parse_lock(text: str) -> tuple[LockedLibrary, ...]:
    """The libraries the lock `text` pins, in its order, each with the wheels a Linux worker can use.

    Leaves out the flow library and local projects. Raises `PackageFileError` ("lock") for a
    lock over the cap or not TOML, a library not named as PEP 508 names a project (the server
    builds an index's address from it), a library with no version, a condition (marker) that can't
    be read, a wheel with no SHA-256, and a library with no wheel for Linux on a processor family
    its condition holds for. A library whose condition holds on no Linux worker is left out.
    """
    if len(text.encode("utf-8")) > MOST_SMALL_FILE:
        raise _too_large(LOCK, "lock")
    try:
        lock = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise _refused_lock(f"{LOCK} is not TOML") from None
    libraries = (_locked_library(each) for each in _tables(lock.get("packages", [])) if _is_fetched(each))
    return tuple(each for each in libraries if each is not None)


def read_lock(archive: zipfile.ZipFile) -> tuple[LockedLibrary, ...]:
    """The libraries the package file's lock pins, as `parse_lock` gives them; refused ("lock") when there is no lock."""
    content = _small_member(archive, LOCK, "lock")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise _refused_lock(f"{LOCK} is not TOML") from None
    return parse_lock(text)


def bundled_files(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """The libraries' wheels the package file carries under `libraries/`, by file name; folders below it are not read."""
    found: dict[str, zipfile.ZipInfo] = {}
    for info in archive.infolist():
        name = info.filename.removeprefix(LIBRARIES)
        if info.filename.startswith(LIBRARIES) and name and "/" not in name:
            found[name] = info
    return found


def _manifest_json(manifest: Manifest) -> bytes:
    """The manifest as the file holds it: JSON with sorted keys, with its format."""
    fields = {
        "format": FORMAT,
        "package": manifest.package,
        "version": manifest.version,
        "summary": manifest.summary,
        "contract": manifest.contract,
        "wheel": manifest.wheel,
        "bundled": manifest.bundled,
        "catalog": manifest.catalog,
    }
    return (json.dumps(fields, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_package_file(
    path: Path, manifest: Manifest, lock_text: str, wheel: Path, libraries: Iterable[Path] = ()
) -> str:
    """Writes the package file to `path` and gives its checksum.

    The wheel goes in under the manifest's name for it, each library under `libraries/`.
    Raises `PackageFileError`, before writing anything, for a manifest `read_manifest` would
    refuse, or a manifest or lock over the cap.
    """
    content = _manifest_json(manifest)
    _manifest_of(json.loads(content))
    if len(content) > MOST_SMALL_FILE:
        raise _too_large(MANIFEST, "file")
    lock = lock_text.encode("utf-8")
    if len(lock) > MOST_SMALL_FILE:
        raise _too_large(LOCK, "lock")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST, content)
        archive.writestr(LOCK, lock)
        archive.write(wheel, manifest.wheel)
        for library in libraries:
            archive.write(library, LIBRARIES + library.name)
    return sha256_of(path)


def sha256_of(path: Path) -> str:
    """The SHA-256 of the file at `path`, as 64 lower-case hex digits, read a chunk at a time."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_READ_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
