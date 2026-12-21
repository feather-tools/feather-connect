"""The registry's files, kept in Postgres behind one small interface (package-registry, design decisions 3 and 4).

`RegistryStorage` writes a file from a stream of bytes under a size cap, hashing as it goes,
reads it back as a stream, opens it as a seekable file for `zipfile`, and removes it; object
storage could replace the Postgres one later (#64 point 2). `PostgresStorage` keeps a file as a
`fcon.stored_file` row, audited, and its bytes as 1 MB `fcon.stored_file_chunk` rows, each
written in a short transaction of its own with plain SQL, never audited, so the audit log never
holds a file's contents (ADR 0044). A file is incomplete until every chunk is in and its hash is
the one expected; nothing reads an incomplete file, and the sweeper removes one left for a day.
Files are kept per tenant, keyed by their SHA-256.
"""

import errno
import hashlib
import io
from collections.abc import Buffer, Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Protocol

from fcon_server.store.context import Context
from fcon_server.store.tables import STORED_FILE
from fcon_server.store.transaction import Store, Transaction

CHUNK_BYTES = 1 << 20  # 1 MB a chunk, each in its own short transaction (design decision 3)


class FileTooLargeError(Exception):
    """A stream went past the most bytes its file may have."""

    def __init__(self, most_bytes: int) -> None:
        super().__init__(f"the file has more than {most_bytes} bytes")
        self.most_bytes = most_bytes


class ChecksumMismatchError(Exception):
    """A stream's SHA-256 is not the one its file was to have."""

    def __init__(self, expected: str, found: str) -> None:
        super().__init__(f"the file's SHA-256 is {found}, not {expected}")
        self.expected = expected
        self.found = found


class NotStoredError(Exception):
    """No complete file has this SHA-256 in the tenant's registry."""

    def __init__(self, sha256: str) -> None:
        super().__init__(f"no complete file {sha256} is stored")
        self.sha256 = sha256


@dataclass(frozen=True)
class StoredFile:
    """A complete file of the registry: its SHA-256 and its size in bytes."""

    sha256: str
    size: int


class RegistryStorage(Protocol):
    """Where the registry keeps one tenant's files, each by its SHA-256."""

    def write(self, sha256: str, chunks: Iterable[bytes], most_bytes: int) -> StoredFile:
        """Keeps the file `chunks` stream, which must hash to `sha256` and have at most `most_bytes` bytes.

        A file kept already is not read again. Raises `FileTooLargeError` or
        `ChecksumMismatchError`, leaving the file incomplete for the caller to remove.
        """
        ...

    def read(self, sha256: str) -> Iterator[bytes]:
        """The complete file's bytes, chunk by chunk; raises `NotStoredError` when there is none."""
        ...

    def open(self, sha256: str) -> io.RawIOBase:
        """The complete file as a seekable file read on demand; raises `NotStoredError` when there is none."""
        ...

    def remove(self, sha256: str) -> None:
        """Removes the file, complete or not; nothing when there is none, or a version or library still names it."""
        ...


class CheckedPieces:
    """A stream regrouped into whole `CHUNK_BYTES` pieces, counted against a cap and hashed as it goes.

    Iterating it gives each piece; it raises `FileTooLargeError` as soon as more than
    `most_bytes` have arrived, and `ChecksumMismatchError` after the last piece when the stream's
    SHA-256 is not `sha256`. `size` is the bytes that arrived.
    """

    def __init__(self, chunks: Iterable[bytes], sha256: str, most_bytes: int) -> None:
        self._chunks = chunks
        self._sha256 = sha256
        self._most_bytes = most_bytes
        self.size = 0

    def __iter__(self) -> Iterator[bytes]:
        """The stream's pieces, each `CHUNK_BYTES` long but the last."""
        digest = hashlib.sha256()
        waiting = bytearray()
        for chunk in self._chunks:
            self.size += len(chunk)
            if self.size > self._most_bytes:
                raise FileTooLargeError(self._most_bytes)
            digest.update(chunk)
            waiting += chunk
            while len(waiting) >= CHUNK_BYTES:
                yield bytes(waiting[:CHUNK_BYTES])
                del waiting[:CHUNK_BYTES]
        if waiting:
            yield bytes(waiting)
        if digest.hexdigest() != self._sha256:
            raise ChecksumMismatchError(self._sha256, digest.hexdigest())


class ChunkedFile(io.RawIOBase):
    """A file of `size` bytes kept in chunks of `chunk_bytes`, read on demand through `read_chunk(number)`.

    Seekable, so `zipfile` reads one member without reading the rest; it keeps the last chunk it
    read, so reading along a chunk asks for it once. A chunk that comes back short ends the read
    there, so a broken file reads as truncated rather than looping.
    """

    def __init__(self, size: int, chunk_bytes: int, read_chunk: Callable[[int], bytes]) -> None:
        super().__init__()
        self._size = size
        self._chunk_bytes = chunk_bytes
        self._read_chunk = read_chunk
        self._position = 0
        self._kept: tuple[int, bytes] | None = None

    def readable(self) -> bool:
        """Always: the file is read, never written."""
        return True

    def seekable(self) -> bool:
        """Always: any place in the file can be read."""
        return True

    def tell(self) -> int:
        """Where the next read starts."""
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET, /) -> int:
        """Moves to `offset` from the start, the current place or the end, as `whence` says; gives the new place.

        Raises `OSError` for a place before the start, as a file on disk does (`zipfile` counts on
        it), and `ValueError` for an unknown `whence`.
        """
        starts = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}
        if whence not in starts:
            raise ValueError(f"whence is 0, 1 or 2, not {whence}")
        place = starts[whence] + offset
        if place < 0:
            raise OSError(errno.EINVAL, "a place before the file's start")
        self._position = place
        return place

    def readinto(self, buffer: Buffer, /) -> int:
        """Fills `buffer` from the current place, across chunks, up to the file's end; gives the bytes read."""
        view = memoryview(buffer).cast("B")
        done = 0
        while done < len(view) and self._position < self._size:
            number, offset = divmod(self._position, self._chunk_bytes)
            piece = self._chunk(number)[offset : offset + len(view) - done]
            if not piece:
                break
            view[done : done + len(piece)] = piece
            done += len(piece)
            self._position += len(piece)
        return done

    def _chunk(self, number: int) -> bytes:
        """The chunk `number`, from the one kept when it is that one."""
        if self._kept is None or self._kept[0] != number:
            self._kept = (number, self._read_chunk(number))
        return self._kept[1]


@dataclass(frozen=True)
class _File:
    """A stored file's row as the storage reads it."""

    size: int
    is_complete: bool
    row_version: int


@dataclass(frozen=True)
class _Chunk:
    """One chunk's bytes."""

    data: bytes


_FILE = """
    SELECT size, is_complete, row_version FROM fcon.stored_file
    WHERE tenant_id = %(tenant_id)s AND sha256 = %(sha256)s
"""
_LOCKED_FILE = _FILE + " FOR UPDATE"
_REMOVE_CHUNKS = "DELETE FROM fcon.stored_file_chunk WHERE tenant_id = %(tenant_id)s AND sha256 = %(sha256)s"
# One chunk, from a VALUES row named for the tenant scope the store's check wants on every statement.
_ADD_CHUNK = """
    INSERT INTO fcon.stored_file_chunk (tenant_id, sha256, number, data, created_at, created_by)
    SELECT chunk.tenant_id, chunk.sha256, chunk.number, chunk.data, %(stamped_at)s, %(stamped_by)s
    FROM (VALUES (%(tenant_id)s::text, %(sha256)s::text, %(number)s::integer, %(data)s::bytea))
        AS chunk (tenant_id, sha256, number, data)
    WHERE chunk.tenant_id = %(tenant_id)s
"""
_CHUNK = """
    SELECT data FROM fcon.stored_file_chunk
    WHERE tenant_id = %(tenant_id)s AND sha256 = %(sha256)s AND number = %(number)s
"""


@dataclass(frozen=True)
class _Named:
    """Whether a row names a file."""

    named: bool


_NAMED = """
    SELECT true AS named FROM fcon.published_version WHERE tenant_id = %(tenant_id)s AND checksum = %(sha256)s
    UNION ALL
    SELECT true FROM fcon.package_library WHERE tenant_id = %(tenant_id)s AND sha256 = %(sha256)s
    LIMIT 1
"""


def remove_file(tx: Transaction, sha256: str) -> bool:
    """Removes the file's chunks, then its row, audited, unless a version or a library names it; whether it did."""
    found = tx.fetch_one(_File, _LOCKED_FILE, {"sha256": sha256})
    if found is None or tx.fetch_one(_Named, _NAMED, {"sha256": sha256}) is not None:
        return False
    tx.execute(_REMOVE_CHUNKS, {"sha256": sha256})
    tx.delete(STORED_FILE, {"sha256": sha256}, found.row_version)
    return True


def empty_file(tx: Transaction, sha256: str) -> bool:
    """Removes a file's bytes but keeps its row, emptied and incomplete, for the rows that name it; whether it did.

    For a withdrawn version's file and a library no kept version uses (package-install, design
    decision 7): their rows stay, so the file's row they name stays too. Nothing reads an
    incomplete file, and a publish that needs it again stores it again.
    """
    found = tx.fetch_one(_File, _LOCKED_FILE, {"sha256": sha256})
    if found is None or not found.is_complete:
        return False
    tx.execute(_REMOVE_CHUNKS, {"sha256": sha256})
    tx.update(STORED_FILE, {"sha256": sha256}, {"size": 0, "is_complete": False}, found.row_version)
    return True


def reserve_file(tx: Transaction, sha256: str) -> None:
    """Adds the file's row, incomplete and empty, unless the tenant has one: for a row that names it before it is written."""
    tx.insert_if_absent(STORED_FILE, {"sha256": sha256, "size": 0, "is_complete": False})


class PostgresStorage:
    """The registry's files of one tenant, kept in the store: `RegistryStorage` in Postgres."""

    def __init__(self, store: Store, context: Context) -> None:
        self._store = store
        self._context = context

    def write(self, sha256: str, chunks: Iterable[bytes], most_bytes: int) -> StoredFile:
        """Keeps the file `chunks` stream, chunk by chunk, each in its own transaction (`RegistryStorage.write`).

        An incomplete file of the same hash is started over.
        """
        with self._store.transaction(self._context) as tx:
            reserve_file(tx, sha256)
            found = tx.fetch_one(_File, _LOCKED_FILE, {"sha256": sha256})
            if found is None:  # pragma: no cover - reserved a line above, in this transaction
                raise NotStoredError(sha256)
            if found.is_complete:
                return StoredFile(sha256, found.size)
            tx.execute(_REMOVE_CHUNKS, {"sha256": sha256})
            # Starting over takes a new row version, so a writer still busy with the file fails at the end.
            started = tx.update(STORED_FILE, {"sha256": sha256}, {"size": 0}, found.row_version)
        pieces = CheckedPieces(chunks, sha256, most_bytes)
        for number, piece in enumerate(pieces):
            with self._store.transaction(self._context) as tx:
                tx.execute(_ADD_CHUNK, {"sha256": sha256, "number": number, "data": piece, **tx.stamp()})
        self._check_kept(sha256, pieces.size)
        # At the row version this writer started at: a writer that started the file over since, or
        # the sweeper's removal, makes this one fail rather than mark another's chunks complete.
        with self._store.transaction(self._context) as tx:
            completed = {"size": pieces.size, "is_complete": True}
            tx.update(STORED_FILE, {"sha256": sha256}, completed, started)
        return StoredFile(sha256, pieces.size)

    def _check_kept(self, sha256: str, size: int) -> None:
        """Reads back what was kept and refuses it unless it is `size` bytes with the SHA-256 `sha256`.

        What arrived was hashed on the way in; this checks what the database holds, so no chunk
        another writer put there, or changed, is ever marked complete (review round 1).
        """
        digest = hashlib.sha256()
        kept = 0
        for number in range(-(-size // CHUNK_BYTES)):
            chunk = self._chunk(sha256, number)
            digest.update(chunk)
            kept += len(chunk)
        if kept != size or digest.hexdigest() != sha256:
            raise ChecksumMismatchError(sha256, digest.hexdigest())

    def read(self, sha256: str) -> Iterator[bytes]:
        """The complete file's bytes, each chunk read in its own transaction (`RegistryStorage.read`)."""
        size = self._complete_size(sha256)
        for number in range(-(-size // CHUNK_BYTES)):
            yield self._chunk(sha256, number)

    def open(self, sha256: str) -> io.RawIOBase:
        """The complete file as a `ChunkedFile` reading its chunks from the store (`RegistryStorage.open`)."""
        size = self._complete_size(sha256)
        return ChunkedFile(size, CHUNK_BYTES, lambda number: self._chunk(sha256, number))

    def remove(self, sha256: str) -> None:
        """Removes the file unless a row names it, in one transaction (`RegistryStorage.remove`, `remove_file`)."""
        with self._store.transaction(self._context) as tx:
            remove_file(tx, sha256)

    def _complete_size(self, sha256: str) -> int:
        """The complete file's size; raises `NotStoredError` when it is missing or incomplete."""
        with self._store.transaction(self._context) as tx:
            found = tx.fetch_one(_File, _FILE, {"sha256": sha256})
        if found is None or not found.is_complete:
            raise NotStoredError(sha256)
        return found.size

    def _chunk(self, sha256: str, number: int) -> bytes:
        """The file's chunk `number`, read in a transaction of its own; empty when it is missing."""
        with self._store.transaction(self._context) as tx:
            found = tx.fetch_one(_Chunk, _CHUNK, {"sha256": sha256, "number": number})
        return b"" if found is None else found.data
