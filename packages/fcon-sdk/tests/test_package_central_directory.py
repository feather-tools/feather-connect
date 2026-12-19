"""Tests of the check a package file's zip directory gets before `zipfile` opens it (#65; design decision 1).

`zipfile.ZipFile` reads the whole central directory into memory and makes an object per entry
before anyone can count them, so the end record's declared entries and directory size are read
first, from the end of the file, the Zip64 one too when the file has one. The zips here are
built in memory, their end records rewritten by hand where they must declare what no writer
would.
"""

import io
import struct
import zipfile

import pytest

from fcon_sdk.package_file import MOST_DIRECTORY_BYTES, MOST_ENTRIES, PackageFileError, check_central_directory

END = struct.Struct("<4s4H2LH")
ZIP64_END = struct.Struct("<4sQ2H2L4Q")
ZIP64_LOCATOR = struct.Struct("<4sLQL")


def a_zip(entries: int = 2, comment: bytes = b"") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for number in range(entries):
            archive.writestr(f"member-{number}", b"x")
        archive.comment = comment
    return buffer.getvalue()


def declaring(data: bytes, entries: int | None = None, directory_bytes: int | None = None) -> bytes:
    """The zip `data`, with no comment, its end record declaring the entries and directory bytes given."""
    fields = list(END.unpack(data[-END.size :]))
    fields[3] = fields[4] = fields[4] if entries is None else entries
    fields[5] = fields[5] if directory_bytes is None else directory_bytes
    return data[: -END.size] + END.pack(*fields)


def with_zip64_end(data: bytes, entries: int | None = None, directory_bytes: int | None = None) -> bytes:
    """The zip `data` given a Zip64 end record and locator, as a writer adds for a large file, declaring what is given."""
    fields = END.unpack(data[-END.size :])
    real_entries, real_bytes, directory_at = fields[4], fields[5], fields[6]
    record_at = len(data) - END.size
    record = ZIP64_END.pack(
        b"PK\x06\x06",
        ZIP64_END.size - 12,
        45,
        45,
        0,
        0,
        real_entries if entries is None else entries,
        real_entries if entries is None else entries,
        real_bytes if directory_bytes is None else directory_bytes,
        directory_at,
    )
    locator = ZIP64_LOCATOR.pack(b"PK\x06\x07", 0, record_at, 1)
    end = END.pack(b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return data[:record_at] + record + locator + end


def refusal(data: bytes) -> PackageFileError:
    with pytest.raises(PackageFileError) as raised:
        check_central_directory(io.BytesIO(data))
    assert raised.value.check == "file"
    return raised.value


TOO_MANY = f"the package file holds more than {MOST_ENTRIES} entries"
TOO_LARGE = f"the package file's list of entries is larger than {MOST_DIRECTORY_BYTES:,} bytes"


@pytest.mark.parametrize(
    "data",
    [a_zip(), a_zip(comment=b"a comment"), with_zip64_end(a_zip()), b"PK\x03\x04" + with_zip64_end(a_zip())],
    ids=["plain", "with-a-comment", "zip64", "zip64-after-other-bytes"],
)
def test_a_zip_within_the_caps_passes_and_opens(data: bytes) -> None:
    check_central_directory(io.BytesIO(data))

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert len(archive.infolist()) == 2


def test_a_zip_of_more_entries_than_the_most_is_refused() -> None:
    assert refusal(a_zip(MOST_ENTRIES + 1)).problem == TOO_MANY


def test_a_zip_of_the_most_entries_passes() -> None:
    check_central_directory(io.BytesIO(a_zip(MOST_ENTRIES)))


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (declaring(a_zip(), entries=0xFFFF), TOO_MANY),
        (declaring(a_zip(), directory_bytes=MOST_DIRECTORY_BYTES + 1), TOO_LARGE),
        (with_zip64_end(a_zip(), entries=10_000_000), TOO_MANY),
        (with_zip64_end(a_zip(), directory_bytes=4_000_000_000), TOO_LARGE),
        (b"PK\x03\x04" + with_zip64_end(a_zip(), entries=10_000_000), TOO_MANY),
    ],
    ids=["entries", "directory-bytes", "zip64-entries", "zip64-directory-bytes", "zip64-after-other-bytes"],
)
def test_a_zip_declaring_more_than_the_caps_is_refused_before_it_is_opened(data: bytes, problem: str) -> None:
    assert refusal(data).problem == problem


def test_a_zip_with_a_comment_declaring_too_many_entries_is_refused() -> None:
    data = a_zip(comment=b"a comment")
    end_at = data.rindex(b"PK\x05\x06")
    fields = list(END.unpack(data[end_at : end_at + END.size]))
    fields[3] = fields[4] = 5000

    assert refusal(data[:end_at] + END.pack(*fields) + data[end_at + END.size :]).problem == TOO_MANY


def with_zip64_record_damaged(data: bytes) -> bytes:
    record_at = len(data) - END.size - ZIP64_LOCATOR.size - ZIP64_END.size
    return data[:record_at] + b"XXXX" + data[record_at + 4 :]


@pytest.mark.parametrize(
    "data",
    [b"", b"not a zip", b"PK\x05\x06 cut short", a_zip(entries=0)],
    ids=["empty", "not-a-zip", "an-end-record-cut-short", "a-zip-of-no-entries"],
)
def test_a_file_with_no_end_record_to_doubt_is_left_to_zipfile(data: bytes) -> None:
    check_central_directory(io.BytesIO(data))


def test_a_zip64_end_with_its_record_damaged_is_refused_by_what_its_end_record_declares() -> None:
    assert refusal(with_zip64_record_damaged(with_zip64_end(a_zip()))).problem == TOO_MANY


def test_a_zip64_locator_pointing_past_its_own_place_is_left_to_zipfile() -> None:
    data = with_zip64_end(a_zip())
    locator_at = len(data) - END.size - ZIP64_LOCATOR.size
    pointing_far = data[:locator_at] + ZIP64_LOCATOR.pack(b"PK\x06\x07", 0, 2**64 - 1, 1) + data[-END.size :]

    check_central_directory(io.BytesIO(pointing_far))
