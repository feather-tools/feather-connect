"""Publishing a package file given whole: the dashboard's way to `publish` (publish-page-and-roles, design decision 2).

`fcon publish` says the package, the version and the checksum before it sends the file; a browser
sends only the file. So the Packages page keeps the file on disk while it arrives, and
`publish_file` reads the three from it, then calls `publish`, with its checks, limits and words. A
file refused before `publish` could name it is audited against the tenant and logged, once, and an
unreadable one counts towards the hour's publishes, as the API's do. The
name the browser gives the file is never used: anyone can type it.
"""

import hashlib
import logging
from collections.abc import Iterator
from typing import BinaryIO

from fcon_sdk.package_file import Manifest, read_manifest
from fcon_server.registry.limits import Limits, admit, oversized
from fcon_server.registry.publishing import Published, Registry, Upload, open_package_file, publish, read_from
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.registry.storage import CHUNK_BYTES
from fcon_server.store.tables import PUBLISHED_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.registry")


def publish_file(registry: Registry, caller: Caller, file: BinaryIO, size: int) -> Published:
    """Publishes `file`, of `size` bytes and read from any place, as the package and version it names.

    Raises what `publish` raises, and `PublishRefusedError` for a file that names no package.
    """
    require(registry.store, caller, Action.PUBLISH)
    try:
        manifest = _manifest_of(registry.store, caller, file, size)
    except PublishRefusedError as refused:
        _put_on_record(registry.store, caller, refused)
        raise
    checksum = hashlib.sha256()
    for chunk in _chunks(file):
        checksum.update(chunk)
    upload = Upload(manifest.package, manifest.version, checksum.hexdigest(), size, _chunks(file))
    return publish(registry, caller, upload)


def refuse_oversized(store: Store, caller: Caller, size: int, limits: Limits) -> PublishRefusedError:
    """The refusal, audited and logged, of a file whose `size` was over the cap before it had all arrived."""
    refused = oversized(size, limits)
    _put_on_record(store, caller, refused)
    return refused


def _manifest_of(store: Store, caller: Caller, file: BinaryIO, size: int) -> Manifest:
    """The file's description of itself.

    Raises `PublishRefusedError` for a file that has none, which `publish` never sees: so its size
    and the hour's rate are checked here, before that is said, and the attempt is counted.
    """
    try:
        with open_package_file(file) as archive:
            return read_from(archive, read_manifest)
    except PublishRefusedError:
        with store.transaction(caller.context) as tx:
            admit(tx, size, caller.context.actor)
        raise


def _chunks(file: BinaryIO) -> Iterator[bytes]:
    """The file's bytes from its start, a chunk at a time."""
    file.seek(0)
    while chunk := file.read(CHUNK_BYTES):
        yield chunk


def _put_on_record(store: Store, caller: Caller, refused: PublishRefusedError) -> None:
    """Audits the refusal against the tenant, as no version is known, and logs it once."""
    context = caller.context
    with store.transaction(context) as tx:
        tx.refuse(PUBLISHED_VERSION, "", f"{refused.check}: {refused.problem}")
    logger.warning(
        "tenant %s: publish of an uploaded file refused by its %s check: %s; request %s",
        context.tenant_id,
        refused.check,
        refused.problem,
        context.request_id,
    )
