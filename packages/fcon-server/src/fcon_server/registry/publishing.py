"""Publishing a package version into the registry (package-registry, design decisions 3, 5 and 7).

The API's publish route calls `publish` with the caller and the upload: the address's package
and version, the declared checksum and length, and the body as it arrives. In order: the caller's
right; the address; the declared length against the file cap, before a byte is read; the rate,
which counts every attempt that passes it; then the version row, created incomplete (a version
published with the same checksum is "already published", with another is refused, an incomplete
one is taken over); the declared length against the quota's room. The body is stored chunk by
chunk and its hash compared, then what was kept is read back and checked; the quota checked; the manifest and lock read with
`fcon_sdk.package_file`, never the code; each library wheel the lock pins taken from the file or
fetched from the tenant's indexes, or linked when the tenant keeps it already; and the version
marked published in a short last transaction. Every refusal names its check, is audited in a
transaction of its own and logged once under `fcon.registry`, and leaves nothing of the version
behind. A publish that breaks otherwise leaves an incomplete version, which the same command
takes over and the sweeper removes after a day. Publishing needs no reason in a protected
environment: it changes nothing that runs.
"""

import io
import logging
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import BinaryIO, Literal
from uuid import UUID

from fcon_sdk.package_file import (
    LockedLibrary,
    LockedWheel,
    Manifest,
    PackageFileError,
    bundled_files,
    check_central_directory,
    read_lock,
    read_manifest,
)
from fcon_server.connections.sealing import CannotOpenError, EncryptionKey
from fcon_server.registry.administration import NoKeyForPasswordError, indexes_to_ask
from fcon_server.registry.checks import check_address, check_described
from fcon_server.registry.indexes import (
    Fetching,
    IndexUnreachableError,
    NotOnAnyIndexError,
    OtherContentsError,
    PackageIndex,
    download,
    find_wheel,
)
from fcon_server.registry.limits import (
    Limits,
    check_file_size,
    check_quota,
    check_rate,
    kept_under,
    lock_and_measure,
    lock_limits,
    note_attempt,
    publishes_in_the_last_hour,
)
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.registry.storage import (
    CHUNK_BYTES,
    ChecksumMismatchError,
    FileTooLargeError,
    PostgresStorage,
    RegistryStorage,
    reserve_file,
)
from fcon_server.store.tables import PACKAGE, PACKAGE_LIBRARY, PUBLISHED_VERSION, PUBLISHED_VERSION_LIBRARY
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.registry")

INCOMPLETE, PUBLISHED = "incomplete", "published"
_REBUILD = "Build the package file again with fcon build, then publish it."
_AGAIN = "Publish it again."
_BUNDLE = "build the file with its libraries: fcon build --bundle"
# What zipfile raises for a file it can't read, named one by one (ruff BLE): a bad name's
# UnicodeDecodeError is a ValueError, and a short or failing read an OSError or EOFError.
_DAMAGED = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    ValueError,
    OSError,
    EOFError,
    NotImplementedError,
    RuntimeError,  # an encrypted member
)


@dataclass(frozen=True)
class Upload:
    """A publish as it arrives: the address's package and version, the declared checksum and length, the body."""

    package: str
    version: str
    checksum: str
    length: int
    body: Iterable[bytes] = field(repr=False)


@dataclass(frozen=True)
class KeptLibrary:
    """A library wheel kept for the version: fetched from an index, carried in the file, or kept already."""

    name: str
    version: str
    filename: str
    source: Literal["fetched", "bundled", "kept"]


@dataclass(frozen=True)
class Published:
    """What the command prints: the version, its checksum, whether it was published already, its libraries."""

    package: str
    version: str
    checksum: str
    already: bool
    libraries: tuple[KeptLibrary, ...] = ()


@dataclass(frozen=True)
class Registry:
    """What a publish needs besides its caller: the store, the environment's name, the key and the way to the indexes.

    `key` opens the indexes' passwords (FCON_ENCRYPTION_KEY), None when the server has none.
    """

    store: Store
    environment: str
    key: EncryptionKey | None
    fetching: Fetching


def publish(registry: Registry, caller: Caller, upload: Upload) -> Published:
    """Publishes the upload for an operator or above, or a publishing token, and gives what was kept.

    Raises `NotAllowedError` (audited) for a caller who may not publish, and `PublishRefusedError`
    for a refused file, audited and logged, nothing of the version kept. Anything else, such as a
    body cut off, leaves the version incomplete.
    """
    require(registry.store, caller, Action.PUBLISH)
    attempt = _Attempt(registry, caller, upload)
    try:
        return attempt.run()
    except PublishRefusedError as refused:
        attempt.refused(refused)
        raise


@dataclass(frozen=True)
class _Row:
    """A version's row as a publish reads it."""

    id: UUID
    checksum: str
    state: str
    row_version: int


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


@dataclass(frozen=True)
class _Found:
    """Whether a row was found."""

    found: bool


_PACKAGE_ID = "SELECT id FROM fcon.package WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_VERSION_ROW = """
    SELECT id, checksum, state, row_version FROM fcon.published_version
    WHERE tenant_id = %(tenant_id)s AND package_id = %(package_id)s AND version = %(version)s FOR UPDATE
"""
# A library is kept when its row is there and its file is whole: a library no kept version used
# has had its bytes removed (package-install, design decision 7), and is stored again.
_LIBRARY_KEPT = """
    SELECT true AS found FROM fcon.package_library AS library
    JOIN fcon.stored_file AS file ON file.tenant_id = library.tenant_id AND file.sha256 = library.sha256
    WHERE library.tenant_id = %(tenant_id)s AND file.tenant_id = %(tenant_id)s AND library.sha256 = %(sha256)s
        AND file.is_complete
"""
# The same, locked as it is linked: a withdraw or uninstall empties a library only under its lock
# (`fcon_server.registry.removing`), so one emptied since `_keep` found it is seen here (#160 review).
_LIBRARY_STILL_KEPT = _LIBRARY_KEPT + " FOR SHARE OF library"


class _Attempt:
    """One publish's steps, and what it made so far, so a refusal removes exactly that."""

    def __init__(self, registry: Registry, caller: Caller, upload: Upload) -> None:
        self._registry = registry
        self._context = caller.context
        self._upload = upload
        self._storage: RegistryStorage = PostgresStorage(registry.store, caller.context)
        self._version: _Row | None = None  # the incomplete version this attempt made or took over
        self._indexes: list[PackageIndex] | None = None
        self._kept: list[str] = []  # the SHA-256 of each library wheel kept for the version

    @property
    def _store(self) -> Store:
        """The registry's store."""
        return self._registry.store

    def run(self) -> Published:
        """Runs the checks and steps in order; gives what was kept. Raises `PublishRefusedError` at the first refusal."""
        upload = self._upload
        check_address(upload.package, upload.version, upload.checksum)
        limits = self._check_size_and_rate()
        started = self._start()
        if started is None:
            return Published(upload.package, upload.version, upload.checksum, already=True)
        self._version = started
        self._check_room()
        self._store_body()
        self._check_quota()
        with self._opened() as archive:
            manifest = read_from(archive, read_manifest)
            check_described(manifest, upload.package, upload.version, self._registry.environment)
            libraries = read_from(archive, read_lock)
            kept = tuple(
                self._keep(archive, library, wheel, limits) for library in libraries for wheel in library.wheels
            )
        self._finish(started, manifest)
        logger.info(
            "tenant %s: published %s %s, checksum %s, with %d library wheels; request %s",
            self._context.tenant_id,
            upload.package,
            upload.version,
            upload.checksum,
            len(kept),
            self._context.request_id,
        )
        return Published(upload.package, upload.version, upload.checksum, already=False, libraries=kept)

    def _check_size_and_rate(self) -> Limits:
        """Refuses a declared length over the file cap, before a byte is read, then a caller over its rate.

        A publish that passes is noted as an attempt, which the rate counts however it ends; the
        count and the note are made under the tenant's limits lock, so parallel publishes take turns.
        """
        with self._store.transaction(self._context) as tx:
            limits = lock_limits(tx)
            check_file_size(self._upload.length, limits)
            check_rate(publishes_in_the_last_hour(tx, self._context.actor), limits, self._context.actor)
            note_attempt(tx)
        return limits

    def _start(self) -> _Row | None:
        """The incomplete version row this publish writes, made or taken over; None when it is published already.

        Raises `PublishRefusedError` ("version") when the version is published with another checksum.
        """
        upload = self._upload
        with self._store.transaction(self._context) as tx:
            tx.insert_if_absent(PACKAGE, {"name": upload.package})
            package = tx.fetch_one(_Id, _PACKAGE_ID, {"name": upload.package})
            if package is None:  # pragma: no cover - added a line above, in this transaction
                raise LookupError(upload.package)
            found = tx.fetch_one(_Row, _VERSION_ROW, {"package_id": package.id, "version": upload.version})
            if found is not None and found.state != INCOMPLETE:
                if found.checksum == upload.checksum:
                    return None
                raise PublishRefusedError(
                    "version",
                    f"{upload.package} {upload.version} is already published with another checksum",
                    "Raise the version in the package's pyproject.toml, then build and publish it again.",
                )
            reserve_file(tx, upload.checksum)
            if found is None:
                values = {"package_id": package.id, "version": upload.version, "state": INCOMPLETE}
                made = tx.insert(PUBLISHED_VERSION, values | {"checksum": upload.checksum})
                return _Row(UUID(str(made["id"])), upload.checksum, INCOMPLETE, 1)
            taken = tx.update(PUBLISHED_VERSION, {"id": found.id}, {"checksum": upload.checksum}, found.row_version)
            return _Row(found.id, upload.checksum, INCOMPLETE, taken)

    def _store_body(self) -> None:
        """Stores the body under its checksum, at most its declared length; refuses another hash or length."""
        upload = self._upload
        try:
            stored = self._storage.write(upload.checksum, upload.body, upload.length)
        except FileTooLargeError:
            raise PublishRefusedError(
                "size", f"the body has more than the {upload.length} bytes declared", "Send the file as it is."
            ) from None
        except ChecksumMismatchError as err:
            raise PublishRefusedError(
                "checksum", f"the file that arrived has the checksum {err.found}, not {upload.checksum}", _REBUILD
            ) from None
        if stored.size != upload.length:
            raise PublishRefusedError(
                "checksum",
                f"the file that arrived has {stored.size} bytes, not the {upload.length} declared",
                _AGAIN,
            )

    def _check_room(self) -> None:
        """Refuses a file whose declared length would take the registry over its quota, before a byte is read.

        Bytes kept already under its checksum, by an upload cut off before, are counted once.
        """
        with self._store.transaction(self._context) as tx:
            limits, stored = lock_and_measure(tx)
            check_quota(stored - kept_under(tx, self._upload.checksum) + self._upload.length, limits)

    def _check_quota(self) -> None:
        """Refuses a publish that took the registry over its quota, measured under the tenant's lock."""
        with self._store.transaction(self._context) as tx:
            limits, stored = lock_and_measure(tx)
            check_quota(stored, limits)

    def _opened(self) -> zipfile.ZipFile:
        """The stored file opened as a zip, read on demand (`open_package_file`)."""
        return open_package_file(self._storage.open(self._upload.checksum))

    def _keep(
        self, archive: zipfile.ZipFile, library: LockedLibrary, wheel: LockedWheel, limits: Limits
    ) -> KeptLibrary:
        """Keeps one wheel of a library: linked when kept already, else carried in the file or fetched, then checked."""
        self._kept.append(wheel.sha256)
        with self._store.transaction(self._context) as tx:
            if tx.fetch_one(_Found, _LIBRARY_KEPT, {"sha256": wheel.sha256}) is not None:
                return KeptLibrary(library.name, library.version, wheel.filename, "kept")
        carried = bundled_files(archive).get(wheel.filename)
        source: Literal["fetched", "bundled"] = "fetched" if carried is None else "bundled"
        chunks = self._fetched(library, wheel) if carried is None else _member(archive, carried)
        try:
            self._store_library(library, wheel, chunks, limits)
        except PublishRefusedError:
            self._storage.remove(wheel.sha256)  # no row names it yet: its library row comes once it is kept
            raise
        with self._store.transaction(self._context) as tx:
            values = {"sha256": wheel.sha256, "filename": wheel.filename}
            tx.insert_if_absent(PACKAGE_LIBRARY, values | {"name": library.name, "version": library.version})
        return KeptLibrary(library.name, library.version, wheel.filename, source)

    def _store_library(
        self, library: LockedLibrary, wheel: LockedWheel, chunks: Iterable[bytes], limits: Limits
    ) -> None:
        """Stores a library wheel, within the file cap and its size in the lock, then checks the quota.

        Raises `PublishRefusedError`: "lock" when its bytes are not the lock's hash, "size" over its cap.
        """
        most = min(wheel.size or limits.file_bytes, limits.file_bytes)
        try:
            self._storage.write(wheel.sha256, chunks, most)
        except ChecksumMismatchError:
            problem = f"{library.name} {library.version} does not match the hash its lock gives: {wheel.filename}"
            raise PublishRefusedError(
                "lock", problem, f"Lock {library.name} again (uv lock), then build again."
            ) from None
        except FileTooLargeError:
            problem = f"{wheel.filename} of {library.name} {library.version} has more than {most} bytes"
            raise PublishRefusedError(
                "size", problem, f"Lock {library.name} again (uv lock), then build again."
            ) from None
        self._check_quota()

    def _fetched(self, library: LockedLibrary, wheel: LockedWheel) -> Iterator[bytes]:
        """The wheel's bytes from the first index that lists it; refuses a wheel no index gives as its lock does."""
        fetching = self._registry.fetching
        try:
            found = find_wheel(self._indexes_to_ask(), library.name, wheel, fetching)
        except IndexUnreachableError as err:
            raise _unreachable(err) from None
        except OtherContentsError as err:
            problem = f"{library.name} {library.version} does not match the hash its lock gives: {err}"
            raise PublishRefusedError(
                "lock", problem, f"Lock {library.name} again (uv lock), then build again."
            ) from None
        except NotOnAnyIndexError as err:
            fix = f"Publish {library.name} {library.version} to one of the environment's package indexes, or {_BUNDLE}."
            raise PublishRefusedError("lock", str(err), fix) from None
        try:
            yield from download(found, fetching)
        except IndexUnreachableError as err:
            raise _unreachable(err) from None

    def _indexes_to_ask(self) -> list[PackageIndex]:
        """The tenant's indexes, read once per publish; refuses one whose password can't be opened."""
        if self._indexes is None:
            try:
                with self._store.transaction(self._context) as tx:
                    self._indexes = indexes_to_ask(tx, self._registry.key)
            except (NoKeyForPasswordError, CannotOpenError) as err:
                fix = f"Set FCON_ENCRYPTION_KEY to the key the password was sealed with, set it again, or {_BUNDLE}."
                raise PublishRefusedError("index", str(err), fix) from None
        return self._indexes

    def _finish(self, version: _Row, manifest: Manifest) -> None:
        """Links the libraries and marks the version published with its summary and contract, in one short transaction.

        Raises `PublishRefusedError` ("lock") for a library a withdraw or uninstall emptied meanwhile.
        """
        with self._store.transaction(self._context) as tx:
            for sha256 in sorted(set(self._kept)):
                if tx.fetch_one(_Found, _LIBRARY_STILL_KEPT, {"sha256": sha256}) is None:
                    raise PublishRefusedError(
                        "lock", f"the library wheel {sha256} was removed while this version was published", _AGAIN
                    )
                tx.insert_if_absent(PUBLISHED_VERSION_LIBRARY, {"version_id": version.id, "library_sha256": sha256})
            values = {"state": PUBLISHED, "summary": manifest.summary, "contract": manifest.contract}
            tx.update(PUBLISHED_VERSION, {"id": version.id}, values | {"published_at": tx.now()}, version.row_version)

    def refused(self, refused: PublishRefusedError) -> None:
        """Audits the refusal, logs it once, and removes the version this attempt made and its file."""
        upload = self._upload
        with self._store.transaction(self._context) as tx:
            tx.refuse(PUBLISHED_VERSION, f"{upload.package}/{upload.version}", f"{refused.check}: {refused.problem}")
        logger.warning(
            "tenant %s: publish of %s %s, checksum %s, refused by its %s check: %s; request %s",
            self._context.tenant_id,
            upload.package,
            upload.version,
            upload.checksum,
            refused.check,
            refused.problem,
            self._context.request_id,
        )
        if self._version is None:
            return
        # At the row version this attempt wrote: a publish that took the version over since
        # keeps it, and this one fails as changed by someone else.
        with self._store.transaction(self._context) as tx:
            tx.delete(PUBLISHED_VERSION, {"id": self._version.id}, self._version.row_version)
        self._storage.remove(upload.checksum)


def open_package_file(file: io.RawIOBase | io.BufferedIOBase | BinaryIO) -> zipfile.ZipFile:
    """The `file` opened as a zip, once its end record shows a directory small enough to read whole.

    Raises `PublishRefusedError` ("file") for a directory over its caps, and for any file
    `zipfile` can't open: never an error the API would answer as the server's own.
    """
    try:
        check_central_directory(file)
        return zipfile.ZipFile(file)
    except PackageFileError as err:
        raise PublishRefusedError(err.check, err.problem, err.fix) from None
    except _DAMAGED:
        raise PublishRefusedError("file", "the file is not a package file: it is not a zip archive", _REBUILD) from None


def read_from[T](archive: zipfile.ZipFile, reader: Callable[[zipfile.ZipFile], T]) -> T:
    """What `reader` reads from the package file: its manifest or its lock; refuses what it refuses, naming its check."""
    try:
        return reader(archive)
    except PackageFileError as err:
        raise PublishRefusedError(err.check, err.problem, err.fix) from None


def _unreachable(err: IndexUnreachableError) -> PublishRefusedError:
    """The refusal of a publish whose index could not be reached, naming the index, never its password."""
    return PublishRefusedError(
        "index",
        str(err),
        f"Check the index's address (fcon registry indexes list) and that the server can reach it, or {_BUNDLE}.",
    )


def _member(archive: zipfile.ZipFile, carried: zipfile.ZipInfo) -> Iterator[bytes]:
    """A carried wheel's bytes, read from the file a chunk at a time; refuses a damaged member."""
    try:
        with archive.open(carried) as member:
            while chunk := member.read(CHUNK_BYTES):
                yield chunk
    except _DAMAGED:
        raise PublishRefusedError("file", f"the package file's {carried.filename} is damaged", _REBUILD) from None
