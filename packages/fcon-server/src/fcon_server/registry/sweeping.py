"""Removing a registry upload left incomplete for a day (package-registry, design decision 8).

The sweeper's job (`fcon_server.engine.sweeper.remove_incomplete_uploads`) scans every tenant for
versions and stored files left incomplete for more than a day, by the database's clock, then
calls these in a transaction of the row's tenant. Each rechecks the scan's condition under the
row's lock, so a publish that took the version over or finished it since keeps it; removes the
row with its audit record, and a version's file unless another row names it; and logs the
removal under `fcon.registry`.
"""

import logging
from dataclasses import dataclass
from uuid import UUID

from fcon_server.registry.storage import remove_file
from fcon_server.store.tables import PUBLISHED_VERSION
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.registry")


@dataclass(frozen=True)
class _Stale:
    """A row still left incomplete for a day: its row version, and the file it is or names."""

    row_version: int
    sha256: str


_STALE_VERSION = """
    SELECT row_version, checksum AS sha256 FROM fcon.published_version
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'incomplete'
        AND updated_at < statement_timestamp() - interval '1 day'
    FOR UPDATE
"""
_STALE_FILE = """
    SELECT row_version, sha256 FROM fcon.stored_file
    WHERE tenant_id = %(tenant_id)s AND sha256 = %(sha256)s AND NOT is_complete
        AND updated_at < statement_timestamp() - interval '1 day'
"""


def remove_stale_version(tx: Transaction, version_id: UUID, named: str) -> bool:
    """Removes the version, and its file unless another row names it, if still incomplete a day on; whether it did.

    `named` says which version, for the log line.
    """
    stale = tx.fetch_one(_Stale, _STALE_VERSION, {"id": version_id})
    if stale is None:
        return False
    tx.delete(PUBLISHED_VERSION, {"id": version_id}, stale.row_version)
    remove_file(tx, stale.sha256)
    logger.info("%s: an upload left incomplete for a day, removed", named)
    return True


def remove_stale_file(tx: Transaction, sha256: str, named: str) -> bool:
    """Removes the stored file if still incomplete a day on and named by no row; whether it did.

    `named` says which file, for the log line.
    """
    if tx.fetch_one(_Stale, _STALE_FILE, {"sha256": sha256}) is None or not remove_file(tx, sha256):
        return False
    logger.info("%s: a file left incomplete for a day, removed", named)
    return True
