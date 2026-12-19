"""The package file, `<package>-<version>.fcon`: writing it and reading its parts back (#65; design decision 1; ADR 0042).

A zip archive holding `manifest.json` (what the package is, with its catalog), `pylock.toml`
(every library pinned with its hashes, as `uv export --format pylock.toml` writes it), the
project's wheel at the root and, when bundled, the libraries' wheels under `libraries/`. Its
checksum is the SHA-256 of the whole file. `fcon build` writes it; the server reads the manifest
and the lock of a file someone sent, so every read here is capped and nothing is extracted.
The flow library never imports the server or the command line (convention 6).
"""

import hashlib
import json
import re
import zipfile
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

SUFFIX = ".fcon"
MANIFEST = "manifest.json"
LOCK = "pylock.toml"
LIBRARIES = "libraries/"
FORMAT = 1  # the manifest's own format; a reader refuses another
MOST_ENTRIES = 1000  # members of one file (design decision 1)
MOST_SMALL_FILE = 1_000_000  # bytes: the cap for manifest.json and pylock.toml (design decision 1)

_READ_CHUNK = 1 << 20  # bytes hashed at a time
_PACKAGE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_LONGEST_VERSION = 64
# PEP 440's public version: [N!]N(.N)*[{a|b|rc}N][.postN][.devN], as Python normalises it.
_VERSION = re.compile(r"([0-9]+!)?[0-9]+(\.[0-9]+)*((a|b|rc)[0-9]+)?(\.post[0-9]+)?(\.dev[0-9]+)?")
_WHEEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+!-]*\.whl")
_REBUILD = "Build the package file again with fcon build."
_CORRECT_PYPROJECT = "Correct the package's pyproject.toml, then build the package file again with fcon build."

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
    except zipfile.BadZipFile, zlib.error, EOFError, OSError:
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
