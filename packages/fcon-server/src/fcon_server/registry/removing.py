"""Withdrawing and uninstalling a version (package-install, design decision 7; #64 point 7; spec: package-install).

`withdraw` marks a version withdrawn, for an operator or above: an install without a version
skips it and it can't be installed; a withdrawn version that is installed stays so (#68 warns of
a switched-on one). When it is not installed, its file's bytes go, its row staying (`empty_file`),
and so do the bytes of each library wheel no version with a file links, unless a publish is under
way in the tenant, which might be about to link one. `uninstall` takes an installed version out of
use when it is not switched on and no unfinished task of it is queued, claimed or waiting: workers then remove its
environments (`fcon_server.worker.environment_cache`); its catalog, runs, data and audit stay,
and so does its file, so it can be installed again, unless it is withdrawn, whose file then goes.
Both are audited with the caller's reason, which the API asks for where the environment needs
one; a refusal is audited too. Either cancels a switch to the version in progress (package-switch,
#64 round 1). One `fcon.registry` line each.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.registry.install_refusals import Action as VersionAction
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.storage import empty_file
from fcon_server.registry.switching import cancel_switch_to, is_switched_on
from fcon_server.store.tables import PUBLISHED_VERSION
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.registry")

WITHDRAWN, INSTALLING, PUBLISHED = "withdrawn", "installing", "published"


@dataclass(frozen=True)
class Removed:
    """What withdrawing or uninstalling did: the version, its checksum, whether its file's bytes went.

    `already` when the version was withdrawn before this asked; `libraries_removed`, how many
    library wheels no kept version uses had their bytes removed with it; `switched_on` when a
    withdrawn version stays the package's switched-on version (package-switch).
    """

    package: str
    version: str
    checksum: str
    file_removed: bool
    already: bool = False
    libraries_removed: int = 0
    switched_on: bool = False


@dataclass(frozen=True)
class _Version:
    """A version's row, locked, with its package's name."""

    id: UUID
    package_id: UUID
    package: str
    version: str
    checksum: str
    state: str
    installed_at: datetime | None
    row_version: int


@dataclass(frozen=True)
class _Count:
    """A count."""

    count: int


@dataclass(frozen=True)
class _Sha256:
    """A file's SHA-256."""

    sha256: str


_LOCKED_VERSION = """
    SELECT version.id, version.package_id, package.name AS package, version.version, version.checksum, version.state,
        version.installed_at, version.row_version
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s
        AND package.name = %(package)s AND version.version = %(version)s
    FOR UPDATE OF version
"""
# The version's tasks not ended: queued, claimed or waiting, of a flow of its package.
_UNFINISHED_TASKS = """
    SELECT count(*) AS count FROM fcon.task AS task
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
    WHERE task.tenant_id = %(tenant_id)s AND flow.tenant_id = %(tenant_id)s
        AND task.state IN ('queued', 'claimed', 'waiting') AND task.package_version = %(version)s
        AND flow.package = %(package)s
"""
_PUBLISHES_UNDER_WAY = """
    SELECT count(*) AS count FROM fcon.published_version WHERE tenant_id = %(tenant_id)s AND state = 'incomplete'
"""
# The library wheels kept whole that no version with a whole file links, locked so a publish's
# store of one and this removal happen one after the other (#64 round 1).
_UNUSED_LIBRARIES = """
    SELECT library.sha256 FROM fcon.package_library AS library
    JOIN fcon.stored_file AS file ON file.tenant_id = library.tenant_id AND file.sha256 = library.sha256
    WHERE library.tenant_id = %(tenant_id)s AND file.tenant_id = %(tenant_id)s AND file.is_complete
        AND NOT EXISTS (
            SELECT FROM fcon.published_version_library AS link
            JOIN fcon.published_version AS version ON version.tenant_id = link.tenant_id AND version.id = link.version_id
            JOIN fcon.stored_file AS kept ON kept.tenant_id = version.tenant_id AND kept.sha256 = version.checksum
            WHERE link.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND kept.tenant_id = %(tenant_id)s
                AND link.library_sha256 = library.sha256 AND kept.is_complete
        )
    ORDER BY library.sha256
    FOR UPDATE OF library
"""
# Of those, the ones still unlinked, read in a statement of its own once they are locked: a row
# the lock waited for is checked again against the statement's first view, which misses a link a
# publish committed meanwhile (#160 review, finding 11).
_STILL_UNUSED = """
    SELECT library.sha256 FROM fcon.package_library AS library
    WHERE library.tenant_id = %(tenant_id)s AND library.sha256 = ANY(%(sha256s)s::text[])
        AND NOT EXISTS (
            SELECT FROM fcon.published_version_library AS link
            JOIN fcon.published_version AS version ON version.tenant_id = link.tenant_id AND version.id = link.version_id
            JOIN fcon.stored_file AS kept ON kept.tenant_id = version.tenant_id AND kept.sha256 = version.checksum
            WHERE link.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND kept.tenant_id = %(tenant_id)s
                AND link.library_sha256 = library.sha256 AND kept.is_complete
        )
    ORDER BY library.sha256
"""


def _locked(tx: Transaction, action: VersionAction, package: str, version: str) -> _Version:
    """The version's row, locked; refuses one the registry does not hold published."""
    row = tx.fetch_one(_Version, _LOCKED_VERSION, {"package": package, "version": version})
    if row is None or row.state == "incomplete":
        raise VersionActionRefusedError(
            action, "not-found", f"{package} {version} is not published here", "Check the version's number."
        )
    if row.state == INSTALLING:
        raise VersionActionRefusedError(
            action,
            "installing",
            f"{package} {version} is being installed",
            f"Wait for its install to end (fcon install {package} {version} shows it), then try again.",
        )
    return row


def _remove_bytes(tx: Transaction, row: _Version) -> tuple[bool, int]:
    """Removes the version's file's bytes, then those of each library no kept version uses; what went."""
    file_removed = empty_file(tx, row.checksum)
    under_way = tx.fetch_one(_Count, _PUBLISHES_UNDER_WAY)
    if under_way is not None and under_way.count:
        return file_removed, 0
    locked = [each.sha256 for each in tx.fetch_all(_Sha256, _UNUSED_LIBRARIES)]
    unused = tx.fetch_all(_Sha256, _STILL_UNUSED, {"sha256s": locked})
    return file_removed, sum(empty_file(tx, each.sha256) for each in unused)


def _changed(store: Store, caller: Caller, action: VersionAction, address: tuple[str, str]) -> Removed:
    """Withdraws or uninstalls the version `address` names, in one transaction; refusals audited."""
    package, version = address
    try:
        with store.transaction(caller.context) as tx:
            row = _locked(tx, action, package, version)
            removed = _withdrawn(tx, row) if action == "withdraw" else _uninstalled(tx, row)
    except VersionActionRefusedError as refused:
        with store.transaction(caller.context) as tx:
            tx.refuse(PUBLISHED_VERSION, f"{package}/{version}", f"{action} refused: {refused.problem}")
        logger.warning(
            "tenant %s: %s of %s %s refused: %s; request %s",
            caller.context.tenant_id,
            action,
            package,
            version,
            refused.problem,
            caller.context.request_id,
        )
        raise
    logger.info(
        "tenant %s: %s %s %s, checksum %s; its file's bytes %s, %d unused library wheels emptied; request %s",
        caller.context.tenant_id,
        "withdrew" if action == "withdraw" else "uninstalled",
        package,
        version,
        removed.checksum,
        "removed" if removed.file_removed else "kept",
        removed.libraries_removed,
        caller.context.request_id,
    )
    return removed


def _withdrawn(tx: Transaction, row: _Version) -> Removed:
    """Marks the version withdrawn, cancelling a switch to it; removes its bytes when it is not installed."""
    switched_on = is_switched_on(tx, row.package_id, row.id)
    if row.state == WITHDRAWN:
        return Removed(
            row.package, row.version, row.checksum, file_removed=False, already=True, switched_on=switched_on
        )
    tx.update(PUBLISHED_VERSION, {"id": row.id}, {"state": WITHDRAWN}, row.row_version)
    cancel_switch_to(tx, row.package_id, row.id)
    file_removed, libraries = (False, 0) if row.installed_at is not None else _remove_bytes(tx, row)
    return Removed(row.package, row.version, row.checksum, file_removed, False, libraries, switched_on)


def _uninstalled(tx: Transaction, row: _Version) -> Removed:
    """Takes the installed version out of use, unless unfinished work uses it; removes a withdrawn one's bytes."""
    named = f"{row.package} {row.version}"
    if row.installed_at is None:
        raise VersionActionRefusedError(
            "uninstall", "not-installed", f"{named} is not installed", "There is nothing to uninstall."
        )
    if is_switched_on(tx, row.package_id, row.id):
        raise VersionActionRefusedError(
            "uninstall",
            "switched-on",
            f"{named} is switched on",
            f"Switch {row.package} to another version first: fcon switch {row.package} <version>.",
        )
    cancel_switch_to(tx, row.package_id, row.id)
    unfinished = tx.fetch_one(_Count, _UNFINISHED_TASKS, {"package": row.package, "version": row.version})
    if unfinished is not None and unfinished.count:
        raise VersionActionRefusedError(
            "uninstall",
            "in-use",
            f"unfinished work uses {named}: {unfinished.count} tasks not ended",
            "Wait for its runs to end, or cancel them (fcon runs shows them), then uninstall it.",
        )
    state = WITHDRAWN if row.state == WITHDRAWN else PUBLISHED
    tx.update(PUBLISHED_VERSION, {"id": row.id}, {"state": state, "installed_at": None}, row.row_version)
    file_removed, libraries = _remove_bytes(tx, row) if state == WITHDRAWN else (False, 0)
    return Removed(row.package, row.version, row.checksum, file_removed, libraries_removed=libraries)


def withdraw(store: Store, caller: Caller, package: str, version: str) -> Removed:
    """Withdraws the version, for an operator or above; says whether its file's bytes went.

    Raises `NotAllowedError` (audited), and `VersionActionRefusedError` (audited) for a version
    not published here or being installed.
    """
    require(store, caller, Action.WITHDRAW_VERSIONS)
    return _changed(store, caller, "withdraw", (package, version))


def uninstall(store: Store, caller: Caller, package: str, version: str) -> Removed:
    """Uninstalls the version, for an operator or above; says whether its file's bytes went (a withdrawn one's).

    Raises `NotAllowedError` (audited), and `VersionActionRefusedError` (audited) for a version
    not published here, being installed, not installed, or used by unfinished work.
    """
    require(store, caller, Action.UNINSTALL_VERSIONS)
    return _changed(store, caller, "uninstall", (package, version))
