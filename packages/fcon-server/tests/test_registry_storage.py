"""The registry's storage (package-registry, design decisions 3 and 4; ADR 0042).

A file is written from a stream in 1 MB chunks, hashed as it goes, under a cap, then read back as
a stream or opened as a seekable file for `zipfile`, chunk by chunk. The pure parts run without a
database; the Postgres storage's tests are marked.
"""

import hashlib
import io
import zipfile
from collections.abc import Callable, Iterator

import psycopg
import pytest
from registry_kit import FailingBody

from fcon_server.registry.storage import (
    CHUNK_BYTES,
    CheckedPieces,
    ChecksumMismatchError,
    ChunkedFile,
    FileTooLargeError,
    NotStoredError,
    PostgresStorage,
    StoredFile,
)
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.transaction import Store


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pieces_of(data: bytes, *, given_in: int, most_bytes: int | None = None) -> list[bytes]:
    chunks = [data[at : at + given_in] for at in range(0, len(data), given_in)]
    return list(CheckedPieces(chunks, sha256(data), len(data) if most_bytes is None else most_bytes))


def test_pieces_are_whole_chunks_whatever_sizes_arrive():
    data = bytes(range(256)) * 10_000

    pieces = pieces_of(data, given_in=7_777)

    assert [len(piece) for piece in pieces] == [CHUNK_BYTES, CHUNK_BYTES, len(data) - 2 * CHUNK_BYTES]


def test_pieces_join_up_to_the_bytes_that_arrived():
    data = bytes(range(256)) * 10_000

    assert b"".join(pieces_of(data, given_in=CHUNK_BYTES + 3)) == data


def test_a_stream_over_its_cap_is_refused_once_it_passes_it():
    data = b"x" * 100
    checked = CheckedPieces([data[:60], data[60:]], sha256(data), 99)

    with pytest.raises(FileTooLargeError, match="more than 99 bytes"):
        list(checked)


def test_a_stream_whose_hash_is_another_is_refused_at_its_end():
    checked = CheckedPieces([b"other bytes"], "0" * 64, 100)

    with pytest.raises(ChecksumMismatchError):
        list(checked)


def test_the_pieces_count_the_bytes_that_arrived():
    data = b"twelve bytes"
    checked = CheckedPieces([data], sha256(data), 100)

    list(checked)

    assert checked.size == len(data)


def test_a_stream_of_whole_chunks_ends_with_a_whole_chunk():
    data = b"x" * CHUNK_BYTES

    assert pieces_of(data, given_in=1000) == [data]


def test_empty_chunks_are_skipped():
    data = b"abc"

    assert list(CheckedPieces([b"", data, b""], sha256(data), 10)) == [data]


def a_chunked_file(data: bytes, chunk_bytes: int = 4) -> tuple[ChunkedFile, list[int]]:
    asked: list[int] = []

    def read_chunk(number: int) -> bytes:
        asked.append(number)
        return data[number * chunk_bytes : (number + 1) * chunk_bytes]

    return ChunkedFile(len(data), chunk_bytes, read_chunk), asked


def test_a_chunked_file_reads_across_chunks():
    opened, _ = a_chunked_file(b"0123456789")

    assert opened.read() == b"0123456789"


def test_a_chunked_file_reads_from_where_it_was_sought():
    opened, _ = a_chunked_file(b"0123456789")

    opened.seek(5)

    assert opened.read(3) == b"567"


def test_a_chunked_file_seeks_from_its_end():
    opened, _ = a_chunked_file(b"0123456789")

    assert (opened.seek(-2, io.SEEK_END), opened.read()) == (8, b"89")


def test_a_chunked_file_seeks_from_where_it_is():
    opened, _ = a_chunked_file(b"0123456789")
    opened.read(2)

    assert opened.seek(3, io.SEEK_CUR) == 5


def test_a_chunked_file_refuses_a_place_before_its_start():
    opened, _ = a_chunked_file(b"0123456789")

    with pytest.raises(OSError, match="before the file's start"):
        opened.seek(-1)


def test_a_chunked_file_refuses_an_unknown_whence():
    opened, _ = a_chunked_file(b"0123456789")

    with pytest.raises(ValueError, match="whence"):
        opened.seek(0, 7)


def test_a_chunked_file_reads_nothing_past_its_end():
    opened, _ = a_chunked_file(b"0123456789")
    opened.seek(20)

    assert opened.read(5) == b""


def test_a_chunked_file_reads_each_chunk_once_while_reading_it():
    opened, asked = a_chunked_file(b"0123456789")

    for _ in range(4):
        opened.read(1)

    assert asked == [0]


def test_a_chunked_file_with_a_chunk_missing_stops_short():
    def read_chunk(number: int) -> bytes:
        return b"0123" if number == 0 else b""

    opened = ChunkedFile(10, 4, read_chunk)

    assert opened.read() == b"0123"


def test_zipfile_reads_a_member_of_a_chunked_file():
    written = io.BytesIO()
    with zipfile.ZipFile(written, "w") as archive:
        archive.writestr("manifest.json", '{"format": 1}')
    opened, _ = a_chunked_file(written.getvalue(), chunk_bytes=16)

    with zipfile.ZipFile(opened) as archive:
        assert archive.read("manifest.json") == b'{"format": 1}'


def test_a_chunked_file_is_readable_and_seekable():
    opened, _ = a_chunked_file(b"x")

    assert (opened.readable(), opened.seekable(), opened.tell()) == (True, True, 0)


def file_rows(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT sha256, size, is_complete FROM fcon.stored_file WHERE tenant_id = %s", [context.tenant_id]
        ).fetchall()


def chunk_count(database_url: str, context: Context) -> int:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT count(*) FROM fcon.stored_file_chunk WHERE tenant_id = %s", [context.tenant_id]
        ).fetchone()
    assert row is not None
    return int(str(row[0]))


DATA = bytes(range(256)) * 5_000  # 1.28 MB: two chunks


def stream(data: bytes) -> Iterator[bytes]:
    yield from (data[at : at + 65_536] for at in range(0, len(data), 65_536))


@pytest.mark.database
def test_a_written_file_is_kept_complete_with_its_size(store: Store, tenant: Context, database_url: str):
    stored = PostgresStorage(store, tenant).write(sha256(DATA), stream(DATA), len(DATA))

    assert stored == StoredFile(sha256(DATA), len(DATA))
    assert file_rows(database_url, tenant) == [(sha256(DATA), len(DATA), True)]


@pytest.mark.database
def test_a_written_file_reads_back_as_its_bytes(store: Store, tenant: Context):
    storage = PostgresStorage(store, tenant)
    storage.write(sha256(DATA), stream(DATA), len(DATA))

    assert b"".join(storage.read(sha256(DATA))) == DATA


@pytest.mark.database
def test_a_written_file_opens_as_a_seekable_file(store: Store, tenant: Context):
    storage = PostgresStorage(store, tenant)
    storage.write(sha256(DATA), stream(DATA), len(DATA))

    with storage.open(sha256(DATA)) as opened:
        opened.seek(CHUNK_BYTES - 2)
        assert opened.read(4) == DATA[CHUNK_BYTES - 2 : CHUNK_BYTES + 2]


@pytest.mark.database
def test_a_file_whose_bytes_are_another_hash_is_left_incomplete(store: Store, tenant: Context, database_url: str):
    with pytest.raises(ChecksumMismatchError):
        PostgresStorage(store, tenant).write("0" * 64, stream(DATA), len(DATA))

    assert file_rows(database_url, tenant) == [("0" * 64, 0, False)]


@pytest.mark.database
def test_a_file_over_its_cap_is_left_incomplete(store: Store, tenant: Context, database_url: str):
    with pytest.raises(FileTooLargeError):
        PostgresStorage(store, tenant).write(sha256(DATA), stream(DATA), CHUNK_BYTES)

    assert file_rows(database_url, tenant) == [(sha256(DATA), 0, False)]


@pytest.mark.database
def test_writing_an_incomplete_file_again_starts_it_over(store: Store, tenant: Context, database_url: str):
    storage = PostgresStorage(store, tenant)
    with pytest.raises(FileTooLargeError):
        storage.write(sha256(DATA), stream(DATA), CHUNK_BYTES)

    storage.write(sha256(DATA), stream(DATA), len(DATA))

    assert (b"".join(storage.read(sha256(DATA))), chunk_count(database_url, tenant)) == (DATA, 2)


@pytest.mark.database
def test_writing_a_file_kept_already_reads_nothing(store: Store, tenant: Context):
    storage = PostgresStorage(store, tenant)
    storage.write(sha256(DATA), stream(DATA), len(DATA))

    assert storage.write(sha256(DATA), FailingBody(AssertionError("read")), len(DATA)) == StoredFile(
        sha256(DATA), len(DATA)
    )


@pytest.mark.database
def test_an_incomplete_file_is_not_read(store: Store, tenant: Context):
    storage = PostgresStorage(store, tenant)
    with pytest.raises(FileTooLargeError):
        storage.write(sha256(DATA), stream(DATA), CHUNK_BYTES)

    with pytest.raises(NotStoredError):
        storage.open(sha256(DATA))


@pytest.mark.database
def test_a_file_never_written_is_not_read(store: Store, tenant: Context):
    with pytest.raises(NotStoredError):
        list(PostgresStorage(store, tenant).read(sha256(DATA)))


@pytest.mark.database
def test_a_removed_file_leaves_nothing(store: Store, tenant: Context, database_url: str):
    storage = PostgresStorage(store, tenant)
    storage.write(sha256(DATA), stream(DATA), len(DATA))

    storage.remove(sha256(DATA))

    assert (file_rows(database_url, tenant), chunk_count(database_url, tenant)) == ([], 0)


@pytest.mark.database
def test_removing_a_file_never_written_does_nothing(store: Store, tenant: Context):
    PostgresStorage(store, tenant).remove(sha256(DATA))


@pytest.mark.database
def test_a_files_chunks_are_never_audited(store: Store, tenant: Context, database_url: str):
    PostgresStorage(store, tenant).write(sha256(DATA), stream(DATA), len(DATA))

    with psycopg.connect(database_url) as connection:
        audited = connection.execute(
            "SELECT DISTINCT table_name, action FROM fcon.audit WHERE tenant_id = %s ORDER BY 1, 2",
            [tenant.tenant_id],
        ).fetchall()
    assert audited == [("fcon.stored_file", "insert"), ("fcon.stored_file", "update"), ("fcon.tenant", "insert")]


@pytest.mark.database
def test_the_same_file_of_two_tenants_is_kept_twice(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    other = new_tenant()
    PostgresStorage(store, tenant).write(sha256(DATA), stream(DATA), len(DATA))
    PostgresStorage(store, other).write(sha256(DATA), stream(DATA), len(DATA))

    PostgresStorage(store, tenant).remove(sha256(DATA))

    assert b"".join(PostgresStorage(store, other).read(sha256(DATA))) == DATA


@pytest.mark.database
def test_a_file_whose_kept_bytes_were_changed_is_left_incomplete(store: Store, tenant: Context, database_url: str):
    def changed_once_kept() -> Iterator[bytes]:
        yield from stream(DATA)
        with psycopg.connect(database_url) as connection:  # the first chunk, kept by now, overwritten
            connection.execute(
                "UPDATE fcon.stored_file_chunk SET data = %s WHERE tenant_id = %s AND number = 0",
                [b"x" * CHUNK_BYTES, tenant.tenant_id],
            )

    with pytest.raises(ChecksumMismatchError):
        PostgresStorage(store, tenant).write(sha256(DATA), changed_once_kept(), len(DATA))

    assert file_rows(database_url, tenant) == [(sha256(DATA), 0, False)]


@pytest.mark.database
def test_a_writer_whose_file_another_started_over_fails(store: Store, tenant: Context):
    storage = PostgresStorage(store, tenant)

    def started_over_meanwhile() -> Iterator[bytes]:
        yield DATA[:CHUNK_BYTES]
        with pytest.raises(FileTooLargeError):  # another writer starts over and keeps the same first chunk
            storage.write(sha256(DATA), stream(DATA), CHUNK_BYTES + 5)
        yield DATA[CHUNK_BYTES:]

    with pytest.raises(ChangedBySomeoneElseError):
        storage.write(sha256(DATA), started_over_meanwhile(), len(DATA))
