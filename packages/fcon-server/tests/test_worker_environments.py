"""A version's environment on a worker (package-install, design decision 1; spec: An installed version is ready).

The worker reads the version's file and its library wheels from the registry, checks each one's
SHA-256, picks the wheel this machine loads, and unpacks the wheels into one folder of its cache,
as `pip install --target` would, built in a temporary folder then renamed into place. Nothing
outside the folder is written. The registry is a dict here: no database.
"""

import hashlib
import io
import stat
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from registry_kit import Library, a_package_file

from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.registry.storage import NotStoredError
from fcon_server.worker.environments import (
    SITE,
    LibraryWheel,
    Machine,
    VersionFiles,
    build_environment,
    place_of,
    this_machine,
    wheel_for,
)

X86 = Machine("x86_64", "glibc")


def a_wheel(files: dict[str, str]) -> bytes:
    """A wheel holding `files`, each name and its text."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


class Registry:
    """The registry's files by SHA-256, as a worker reads them."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def keep(self, data: bytes) -> str:
        sha256 = hashlib.sha256(data).hexdigest()
        self.files[sha256] = data
        return sha256

    def read(self, sha256: str) -> Iterator[bytes]:
        if sha256 not in self.files:
            raise NotStoredError(sha256)
        data = self.files[sha256]
        yield from (data[at : at + 7] for at in range(0, len(data), 7))


FLOW_WHEEL = a_wheel({"shop_flows/__init__.py": "NAME = 'shop'\n", "shop_flows-1.3.dist-info/METADATA": "x"})
DATES_WHEEL = a_wheel(
    {
        "tidy_dates/": "",
        "tidy_dates/__init__.py": "DAY = 1\n",
        "tidy_dates-2.1.data/purelib/tidy_more.py": "M = 2\n",
        "tidy_dates-2.1.data/scripts/tidy": "#!/bin/sh\n",
    }
)
DATES = Library("tidy-dates", "2.1", DATES_WHEEL)


def version_files(registry: Registry, tmp_path: Path, libraries: tuple[Library, ...] = (DATES,)) -> VersionFiles:
    """shop-flows 1.3's package file and its libraries, kept in `registry`."""
    file = a_package_file(tmp_path / "built", libraries=libraries, flow_code=FLOW_WHEEL)
    registry.keep(file.path.read_bytes())
    wheels: list[LibraryWheel] = []
    for library in libraries:
        registry.keep(library.data)
        wheels.append(LibraryWheel(library.name, library.version, library.wheel.filename, library.wheel.sha256))
    return VersionFiles("shop-flows", "1.3", file.checksum, tuple(wheels))


def refused(cache: Path, files: VersionFiles, registry: Registry) -> InstallRefusedError:
    with pytest.raises(InstallRefusedError) as refusal:
        build_environment(cache, files, registry, X86)
    assert refusal.value.check == "environment"
    return refusal.value


# Which wheel this machine loads.


def test_a_wheel_for_the_machine_is_chosen_over_one_for_any():
    names = ["a-1-py3-none-any.whl", "a-1-cp314-cp314-manylinux_2_28_x86_64.whl"]

    assert wheel_for(names, X86) == "a-1-cp314-cp314-manylinux_2_28_x86_64.whl"


def test_a_wheel_for_another_processor_or_libc_is_not_chosen():
    names = ["a-1-cp314-cp314-manylinux_2_28_aarch64.whl", "a-1-cp314-cp314-musllinux_1_2_x86_64.whl"]

    assert wheel_for(names, X86) is None
    assert wheel_for(names, Machine("x86_64", "musl")) == "a-1-cp314-cp314-musllinux_1_2_x86_64.whl"
    assert wheel_for(names, Machine("aarch64", "glibc")) == "a-1-cp314-cp314-manylinux_2_28_aarch64.whl"


def test_a_wheel_for_any_platform_serves_every_machine():
    assert wheel_for(["a-1-py3-none-any.whl"], Machine("aarch64", "musl")) == "a-1-py3-none-any.whl"


def test_this_machine_names_its_processor_and_libc():
    machine = this_machine()

    assert machine.processor in ("x86_64", "aarch64", "arm64", "amd64") or machine.processor
    assert machine.libc in ("glibc", "musl")


# Where a wheel's member goes.


@pytest.mark.parametrize(
    ("name", "place"),
    [
        ("tidy_dates/__init__.py", "tidy_dates/__init__.py"),
        ("tidy_dates-2.1.data/purelib/more.py", "more.py"),
        ("tidy_dates-2.1.data/platlib/fast.so", "fast.so"),
        ("tidy_dates-2.1.data/scripts/tidy", None),
        ("tidy_dates-2.1.data/data/share/x", None),
    ],
)
def test_a_members_place_is_as_an_install_into_a_folder_puts_it(name: str, place: str | None):
    assert place_of(name) == place


@pytest.mark.parametrize("name", ["../outside.py", "/etc/passwd", "a/../../b", "C:/x", "a\\..\\b"])
def test_a_member_that_would_leave_the_folder_is_refused(name: str):
    with pytest.raises(InstallRefusedError, match="leaves the environment's folder"):
        place_of(name)


# Building it.


def test_the_package_and_its_libraries_are_unpacked_into_the_versions_folder(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)

    site = build_environment(tmp_path / "cache", files, registry, X86)

    assert site == tmp_path / "cache" / files.checksum / SITE
    assert (site / "shop_flows" / "__init__.py").read_text() == "NAME = 'shop'\n"
    assert (site / "tidy_dates" / "__init__.py").exists()
    assert (site / "tidy_more.py").exists()
    assert not (site / "tidy").exists()
    assert sorted(path.name for path in (tmp_path / "cache").iterdir()) == [files.checksum]


@pytest.mark.skipif(sys.platform == "win32", reason="folders' modes are POSIX's")
def test_a_built_environment_is_readable_by_every_host_and_writable_by_the_worker_alone(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)

    site = build_environment(tmp_path / "cache", files, registry, X86)

    folders = [site.parent, site, site / "shop_flows"]
    assert [stat.S_IMODE(folder.stat().st_mode) for folder in folders] == [0o755] * 3  # host-isolation, decision 4
    assert stat.S_IMODE((site / "shop_flows" / "__init__.py").stat().st_mode) & 0o066 == 0o044  # read, never written


def test_a_folder_built_already_is_used_as_it_is(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)
    first = build_environment(tmp_path / "cache", files, registry, X86)
    registry.files.clear()  # nothing is read again

    assert build_environment(tmp_path / "cache", files, registry, X86) == first


def test_a_folder_another_worker_renamed_into_place_first_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = Registry()
    files = version_files(registry, tmp_path)
    cache = tmp_path / "cache"
    built = build_environment(cache, files, registry, X86)
    taken = tmp_path / "taken"
    built.parent.rename(taken)
    real_rename = Path.rename

    def theirs_first(self: Path, target: Path) -> Path:
        real_rename(taken, target)  # the other worker's rename lands just before this one
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", theirs_first)

    assert build_environment(cache, files, registry, X86) == built
    assert sorted(path.name for path in cache.iterdir()) == [files.checksum]


def test_a_library_whose_bytes_are_not_its_hash_is_refused(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)
    registry.files[DATES.wheel.sha256] = b"changed in the database"

    problem = refused(tmp_path / "cache", files, registry).problem

    assert problem == f"{DATES.wheel.filename} of tidy-dates 2.1 read from the registry does not match its SHA-256"
    assert list((tmp_path / "cache").iterdir()) == []


def test_a_package_file_the_registry_no_longer_holds_is_refused(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)
    del registry.files[files.checksum]

    assert refused(tmp_path / "cache", files, registry).problem == "the registry holds no file of shop-flows 1.3"


def test_a_library_with_no_wheel_for_this_machine_is_refused(tmp_path: Path):
    registry = Registry()
    files = version_files(registry, tmp_path)
    arm_only = LibraryWheel("fast-sums", "1.0", "fast_sums-1.0-cp314-cp314-manylinux_2_28_aarch64.whl", "b" * 64)
    files = VersionFiles(files.package, files.version, files.checksum, (*files.libraries, arm_only))

    problem = refused(tmp_path / "cache", files, registry).problem

    assert problem == "no wheel of fast-sums 1.0 runs on this worker (x86_64, glibc)"


def test_a_wheel_that_is_not_a_zip_is_refused(tmp_path: Path):
    registry = Registry()
    broken = Library("tidy-dates", "2.1", b"not a zip")
    files = version_files(registry, tmp_path, (broken,))

    assert "is not a wheel" in refused(tmp_path / "cache", files, registry).problem


def test_a_wheel_with_a_member_leaving_the_folder_is_refused(tmp_path: Path):
    registry = Registry()
    hostile = Library("tidy-dates", "2.1", a_wheel({"../../escaped.py": "x"}))
    files = version_files(registry, tmp_path, (hostile,))

    assert "leaves the environment's folder" in refused(tmp_path / "cache", files, registry).problem
    assert not (tmp_path / "escaped.py").exists()


def test_only_the_libraries_the_lock_gives_this_processor_are_unpacked(tmp_path: Path):
    """A lock can pin one version for ARM and another for x86-64: each worker unpacks its own."""
    registry = Registry()
    for_x86 = Library("tidy-dates", "2.1", a_wheel({"tidy_dates.py": "V = 21\n"}), "platform_machine == 'x86_64'")
    for_arm = Library("tidy-dates", "1.9", a_wheel({"tidy_dates.py": "V = 19\n"}), "platform_machine == 'aarch64'")
    files = version_files(registry, tmp_path, (for_x86, for_arm))

    site = build_environment(tmp_path / "cache", files, registry, X86)

    assert (site / "tidy_dates.py").read_text() == "V = 21\n"


def test_a_wheel_past_the_folders_size_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.worker.environments.MOST_BYTES", 10)
    registry = Registry()
    files = version_files(registry, tmp_path)

    assert "more than 10 bytes" in refused(tmp_path / "cache", files, registry).problem


def test_a_project_wheel_past_the_folders_size_is_refused_while_it_is_taken_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A highly compressed wheel in the package file can't fill the disk before the unpacking counts it."""
    monkeypatch.setattr("fcon_server.worker.environments.MOST_BYTES", 10)

    def not_reached(*_: object) -> None:
        raise AssertionError("the wheel was taken out whole")

    monkeypatch.setattr("fcon_server.worker.environments._unpack", not_reached)
    registry = Registry()
    files = version_files(registry, tmp_path)

    assert "more than 10 bytes" in refused(tmp_path / "cache", files, registry).problem


def test_a_wheel_past_the_folders_file_count_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.worker.environments.MOST_FILES", 2)
    registry = Registry()
    files = version_files(registry, tmp_path)

    assert "more than 2 files" in refused(tmp_path / "cache", files, registry).problem


def test_a_package_file_whose_manifest_names_no_wheel_in_it_is_refused(tmp_path: Path):
    registry = Registry()
    file = a_package_file(tmp_path / "built", flow_code=FLOW_WHEEL)
    data = io.BytesIO()
    with zipfile.ZipFile(file.path) as source, zipfile.ZipFile(data, "w") as copy:
        for member in source.infolist():
            if member.filename.endswith(".whl"):
                continue
            copy.writestr(member, source.read(member))
    files = VersionFiles("shop-flows", "1.3", registry.keep(data.getvalue()), ())

    assert refused(tmp_path / "cache", files, registry).problem == (
        "the package file of shop-flows 1.3 holds no wheel that can be read"
    )


def test_a_package_file_with_no_manifest_is_refused(tmp_path: Path):
    registry = Registry()
    files = VersionFiles("shop-flows", "1.3", registry.keep(a_wheel({"other.txt": "x"})), ())

    assert refused(tmp_path / "cache", files, registry).problem.startswith("the package file of shop-flows 1.3: ")


def test_a_rename_that_fails_for_another_reason_fails_the_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    registry = Registry()
    files = version_files(registry, tmp_path)

    def failing(self: Path, target: Path) -> Path:
        raise PermissionError(target)

    monkeypatch.setattr(Path, "rename", failing)

    with pytest.raises(PermissionError):
        build_environment(tmp_path / "cache", files, registry, X86)
    assert list((tmp_path / "cache").iterdir()) == []
