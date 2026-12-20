"""Tests of the package file: writing `<package>-<version>.fcon` and reading its manifest, lock and libraries back (#65; design decision 1).

Each test builds its zip in its own folder, by `write_package_file` or by hand where the file
must be one the writer would never make (a zip bomb, too many entries, a manifest not JSON).
"""

import hashlib
import json
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from fcon_sdk.package_file import (
    LIBRARIES,
    LOCK,
    MANIFEST,
    MOST_ENTRIES,
    MOST_SMALL_FILE,
    SUFFIX,
    Manifest,
    PackageFileError,
    bundled_files,
    read_manifest,
    sha256_of,
    write_package_file,
)

CATALOG: dict[str, object] = {
    "package": "shop-flows",
    "version": "0.1.0",
    "flows": [{"name": "shop-flows.orders-sync"}],
}
MANIFEST_OF_SHOP_FLOWS = Manifest(
    package="shop-flows",
    version="0.1.0",
    summary="Flows and connectors for Feather Connect.",
    contract=1,
    wheel="shop_flows-0.1.0-py3-none-any.whl",
    bundled=False,
    catalog=CATALOG,
)
LOCK_TEXT = 'lock-version = "1.0"\ncreated-by = "uv"\n'


def a_wheel(folder: Path, name: str = "shop_flows-0.1.0-py3-none-any.whl", content: bytes = b"a wheel") -> Path:
    path = folder / name
    path.write_bytes(content)
    return path


def a_package_file(folder: Path, manifest: Manifest = MANIFEST_OF_SHOP_FLOWS) -> Path:
    path = folder / f"{manifest.package}-{manifest.version}{SUFFIX}"
    write_package_file(path, manifest, LOCK_TEXT, a_wheel(folder))
    return path


def test_the_manifest_reads_back_as_written(tmp_path: Path) -> None:
    with zipfile.ZipFile(a_package_file(tmp_path)) as archive:
        assert read_manifest(archive) == MANIFEST_OF_SHOP_FLOWS


def test_the_checksum_is_the_files_sha256(tmp_path: Path) -> None:
    path = tmp_path / "shop-flows-0.1.0.fcon"
    checksum = write_package_file(path, MANIFEST_OF_SHOP_FLOWS, LOCK_TEXT, a_wheel(tmp_path))
    assert checksum == hashlib.sha256(path.read_bytes()).hexdigest() == sha256_of(path)


def test_the_file_holds_the_manifest_the_lock_and_the_wheel_by_their_names(tmp_path: Path) -> None:
    with zipfile.ZipFile(a_package_file(tmp_path)) as archive:
        assert sorted(archive.namelist()) == [MANIFEST, LOCK, "shop_flows-0.1.0-py3-none-any.whl"]
        assert archive.read(LOCK).decode() == LOCK_TEXT
        assert archive.read("shop_flows-0.1.0-py3-none-any.whl") == b"a wheel"


def test_the_manifest_is_json_with_its_format_and_sorted_keys(tmp_path: Path) -> None:
    with zipfile.ZipFile(a_package_file(tmp_path)) as archive:
        text = archive.read(MANIFEST).decode()
    written = json.loads(text)
    assert written["format"] == 1 and written["bundled"] is False and written["catalog"] == CATALOG
    assert list(written) == sorted(written)


def test_the_libraries_are_under_their_folder_by_file_name(tmp_path: Path) -> None:
    library = a_wheel(tmp_path, "tidy_dates-2.1-py3-none-any.whl", b"tidy dates")
    path = tmp_path / "shop-flows-0.1.0.fcon"
    write_package_file(
        path, replace(MANIFEST_OF_SHOP_FLOWS, bundled=True), LOCK_TEXT, a_wheel(tmp_path), libraries=[library]
    )
    with zipfile.ZipFile(path) as archive:
        found = bundled_files(archive)
        assert list(found) == ["tidy_dates-2.1-py3-none-any.whl"]
        assert archive.read(found["tidy_dates-2.1-py3-none-any.whl"]) == b"tidy dates"
    assert f"{LIBRARIES}tidy_dates-2.1-py3-none-any.whl" in zipfile.ZipFile(path).namelist()


def test_a_file_with_no_libraries_has_none_bundled(tmp_path: Path) -> None:
    with zipfile.ZipFile(a_package_file(tmp_path)) as archive:
        assert bundled_files(archive) == {}


def refusal(archive_path: Path) -> PackageFileError:
    with zipfile.ZipFile(archive_path) as archive, pytest.raises(PackageFileError) as raised:
        read_manifest(archive)
    return raised.value


def by_hand(folder: Path, members: dict[str, bytes]) -> Path:
    path = folder / "by-hand.fcon"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def manifest_json(**changes: object) -> bytes:
    fields = {
        "format": 1,
        "package": "shop-flows",
        "version": "0.1.0",
        "summary": "Flows and connectors for Feather Connect.",
        "contract": 1,
        "wheel": "shop_flows-0.1.0-py3-none-any.whl",
        "bundled": False,
        "catalog": CATALOG,
    }
    return json.dumps({**fields, **changes}).encode()


def test_more_entries_than_the_most_are_refused(tmp_path: Path) -> None:
    members = {f"filler-{number}": b"" for number in range(MOST_ENTRIES)}
    err = refusal(by_hand(tmp_path, {MANIFEST: manifest_json(), **members}))
    assert err.check == "file" and str(err) == err.problem
    assert err.problem == f"the package file holds more than {MOST_ENTRIES} entries"
    assert err.fix == "Build the package file again with fcon build."


def test_a_file_with_no_manifest_is_refused(tmp_path: Path) -> None:
    err = refusal(by_hand(tmp_path, {LOCK: LOCK_TEXT.encode()}))
    assert (err.check, err.problem) == ("file", "the package file holds no manifest.json")


def test_a_manifest_over_the_cap_is_refused(tmp_path: Path) -> None:
    err = refusal(by_hand(tmp_path, {MANIFEST: manifest_json(summary="x" * MOST_SMALL_FILE)}))
    assert (err.check, err.problem) == ("file", f"manifest.json is larger than {MOST_SMALL_FILE:,} bytes")


def test_a_zip_bomb_is_read_no_further_than_the_cap(tmp_path: Path) -> None:
    path = by_hand(tmp_path, {MANIFEST: b" " * (100 * MOST_SMALL_FILE)})  # 100 MB of spaces, a few kB packed
    assert path.stat().st_size < MOST_SMALL_FILE // 10
    assert refusal(path).problem == f"manifest.json is larger than {MOST_SMALL_FILE:,} bytes"


@pytest.mark.parametrize(
    ("field", "value"),
    [("flag_bits", 0x1), ("compress_type", 99)],
    ids=["said-to-be-encrypted", "an-unknown-compression"],
)
def test_a_manifest_zipfile_will_not_read_is_refused_as_damaged(tmp_path: Path, field: str, value: int) -> None:
    with zipfile.ZipFile(by_hand(tmp_path, {MANIFEST: manifest_json()})) as archive:
        setattr(archive.getinfo(MANIFEST), field, value)  # as a crafted central directory would say
        with pytest.raises(PackageFileError) as raised:
            read_manifest(archive)
    assert (raised.value.check, raised.value.problem) == ("file", "the package file's manifest.json is damaged")


def test_a_manifest_whose_declared_size_lies_is_refused(tmp_path: Path) -> None:
    with zipfile.ZipFile(by_hand(tmp_path, {MANIFEST: manifest_json()})) as archive:
        info = archive.getinfo(MANIFEST)
        info.file_size = 10  # as a crafted central directory would say
        assert info.file_size < len(manifest_json())
        with pytest.raises(PackageFileError) as raised:
            read_manifest(archive)
    assert (raised.value.check, raised.value.problem) == ("file", "the package file's manifest.json is damaged")


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"{not json", "manifest.json is not JSON"),
        (b"\xff\xfe", "manifest.json is not JSON"),
        (b"[1, 2]", "manifest.json is not a JSON object"),
        (manifest_json(format=2), "the package file is of format 2, and this flow library reads format 1"),
        (manifest_json(format=None), "the package file is of format None, and this flow library reads format 1"),
    ],
    ids=["not-json", "not-utf-8", "not-an-object", "a-newer-format", "no-format"],
)
def test_a_manifest_that_cannot_be_read_is_refused(tmp_path: Path, content: bytes, problem: str) -> None:
    err = refusal(by_hand(tmp_path, {MANIFEST: content}))
    assert (err.check, err.problem) == ("file", problem)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"package": ""}, "the manifest gives no package name"),
        ({"package": None}, "the manifest gives no package name"),
        ({"version": ""}, "the manifest gives no version"),
        ({"summary": " "}, "the manifest gives no summary"),
        ({"package": "Shop_Flows"}, "the package name Shop_Flows is not lower-case letters, digits and -"),
        ({"package": "s" * 65}, f"the package name {'s' * 65} is not lower-case letters, digits and -"),
        ({"version": "1." + "0" * 63}, "the version is longer than 64 characters"),
        ({"version": "one"}, "the version one is not a version Python accepts (PEP 440)"),
        ({"version": "1.0-beta"}, "the version 1.0-beta is not a version Python accepts (PEP 440)"),
        ({"wheel": "../shop_flows.whl"}, "the wheel's name ../shop_flows.whl is not a plain file name ending .whl"),
        ({"wheel": "shop_flows.zip"}, "the wheel's name shop_flows.zip is not a plain file name ending .whl"),
        ({"wheel": 7}, "the wheel's name 7 is not a plain file name ending .whl"),
        ({"contract": "1"}, "the manifest gives no contract version as a whole number"),
        ({"contract": True}, "the manifest gives no contract version as a whole number"),
        ({"bundled": "no"}, "the manifest does not say, true or false, whether the libraries are bundled"),
        ({"catalog": []}, "the manifest gives no catalog as a JSON object"),
    ],
    ids=[
        "no-package",
        "package-not-text",
        "no-version",
        "blank-summary",
        "package-not-lower-case",
        "package-too-long",
        "version-too-long",
        "version-not-pep-440",
        "version-not-normalised",
        "wheel-in-a-folder",
        "wheel-not-a-wheel",
        "wheel-not-text",
        "contract-not-a-number",
        "contract-a-boolean",
        "bundled-not-a-boolean",
        "catalog-not-an-object",
    ],
)
def test_a_manifest_that_does_not_describe_its_package_is_refused(
    tmp_path: Path, changes: dict[str, object], problem: str
) -> None:
    err = refusal(by_hand(tmp_path, {MANIFEST: manifest_json(**changes)}))
    assert (err.check, err.problem) == ("description", problem)
    assert err.fix == "Correct the package's pyproject.toml, then build the package file again with fcon build."


@pytest.mark.parametrize("version", ["1", "0.1.0", "2.0.0rc1", "1!3.2", "1.0.post2", "1.0.dev3", "1.0a1.post1.dev2"])
def test_a_pep_440_version_is_accepted(tmp_path: Path, version: str) -> None:
    with zipfile.ZipFile(by_hand(tmp_path, {MANIFEST: manifest_json(version=version)})) as archive:
        assert read_manifest(archive).version == version


def test_the_writer_refuses_a_manifest_the_reader_would_refuse_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "shop-flows-0.1.0.fcon"
    with pytest.raises(PackageFileError) as raised:
        write_package_file(path, replace(MANIFEST_OF_SHOP_FLOWS, summary=""), LOCK_TEXT, a_wheel(tmp_path))
    assert (raised.value.check, raised.value.problem) == ("description", "the manifest gives no summary")
    assert not path.exists()


def test_the_writer_refuses_a_catalog_too_large_for_the_manifest_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "shop-flows-0.1.0.fcon"
    big = replace(MANIFEST_OF_SHOP_FLOWS, catalog={"flows": ["x" * MOST_SMALL_FILE]})
    with pytest.raises(PackageFileError) as raised:
        write_package_file(path, big, LOCK_TEXT, a_wheel(tmp_path))
    assert (raised.value.check, raised.value.problem) == (
        "file",
        f"manifest.json is larger than {MOST_SMALL_FILE:,} bytes",
    )
    assert not path.exists()


def test_the_writer_refuses_a_lock_over_the_cap_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "shop-flows-0.1.0.fcon"
    with pytest.raises(PackageFileError) as raised:
        write_package_file(path, MANIFEST_OF_SHOP_FLOWS, "#" * (MOST_SMALL_FILE + 1), a_wheel(tmp_path))
    assert (raised.value.check, raised.value.problem) == (
        "lock",
        f"pylock.toml is larger than {MOST_SMALL_FILE:,} bytes",
    )
    assert not path.exists()
