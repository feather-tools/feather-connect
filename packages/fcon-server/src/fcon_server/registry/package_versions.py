"""A package's versions as its page lists them (packages-flows-workers-pages, spec: package-switch, package-install).

The newest published first, a page at a time (convention 14), each with its state, who published
it and when, whether it is installed and switched on, and why its last install was refused, with
what to do. With them the package as `fcon packages` shows it, the version of its state row, which
the page's forms send back (design decision 2), and whether an install of it is in progress.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from fcon_server.dashboard.paging import Key
from fcon_server.registry.switching import PackageShown, is_without_worker, read_package
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require

PAGE = 25  # versions a page shows


@dataclass(frozen=True)
class VersionRow:
    """A version of a package: its state, its publishing, and why its last install was refused, if it was.

    `state` is published, installing, installed, refused or withdrawn; a withdrawn version may
    still be installed (`is_installed`) and switched on (`is_on`).
    """

    id: UUID
    version: str
    state: str
    is_installed: bool
    is_on: bool
    published_at: datetime
    published_by: str
    refused_check: str | None
    refused_problem: str | None
    refused_fix: str | None


@dataclass(frozen=True)
class PackagePage:
    """A package, a page of its versions, and the key of the next, older page; None when there is none.

    `read_version` is its state row's version, 0 before its first switch; `installing` the
    versions being installed, on this page or not, waiting for a worker while `is_without_worker`.
    """

    package: PackageShown
    read_version: int
    versions: tuple[VersionRow, ...]
    older: Key | None
    installing: tuple[str, ...]
    is_without_worker: bool


@dataclass(frozen=True)
class _StateVersion:
    """A state row's version."""

    row_version: int


@dataclass(frozen=True)
class _Number:
    """A version's number."""

    version: str


_VERSIONS = """
    SELECT version.id, version.version, version.state, version.installed_at IS NOT NULL AS is_installed,
        coalesce(state.live_version_id = version.id, false) AS is_on,
        version.published_at, version.created_by AS published_by,
        refusal.refused_check, refusal.refused_problem, refusal.refused_fix
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    LEFT JOIN fcon.package_state AS state ON state.tenant_id = %(tenant_id)s AND state.package_id = package.id
    LEFT JOIN LATERAL (
        SELECT request.refused_check, request.refused_problem, request.refused_fix FROM fcon.install_request AS request
        WHERE request.tenant_id = %(tenant_id)s AND request.version_id = version.id
        ORDER BY request.created_at DESC, request.id DESC LIMIT 1
    ) AS refusal ON version.state = 'refused'
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND package.name = %(package)s
        AND version.state <> 'incomplete'
        AND (%(before_at)s::timestamptz IS NULL OR (version.published_at, version.id) < (%(before_at)s, %(before_id)s))
    ORDER BY version.published_at DESC, version.id DESC
    LIMIT %(limit)s
"""
_INSTALLING = """
    SELECT version.version
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND package.name = %(package)s
        AND version.state = 'installing'
    ORDER BY version.published_at DESC, version.id DESC
"""
_STATE_VERSION = """
    SELECT state.row_version FROM fcon.package_state AS state
    JOIN fcon.package AS package ON package.tenant_id = state.tenant_id AND package.id = state.package_id
    WHERE state.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND package.name = %(package)s
"""


def package_page(store: Store, caller: Caller, package: str, before: Key | None = None) -> PackagePage:
    """The package with the page of its versions older than `before` (else the newest); for an operator or above.

    Raises `NotAllowedError` (audited), and `NotFoundError` for a package the registry does not hold.
    """
    require(store, caller, Action.SEE_PACKAGE_VERSIONS)
    params = {
        "package": package,
        "before_at": None if before is None else before.at,
        "before_id": None if before is None else before.id,
        "limit": PAGE + 1,
    }
    with store.transaction(caller.context) as tx:
        # Read first: a switch moved in between is then refused at this version, never overwritten unseen.
        state = tx.fetch_one(_StateVersion, _STATE_VERSION, {"package": package})
        shown = read_package(tx, package)
        if shown is None:
            raise NotFoundError
        rows = tx.fetch_all(VersionRow, _VERSIONS, params)
        installing = tx.fetch_all(_Number, _INSTALLING, {"package": package})
        without_worker = is_without_worker(tx)
        names = names_of(tx, [row.published_by for row in rows])
    versions = tuple(replace(row, published_by=names[row.published_by]) for row in rows[:PAGE])
    older = Key(versions[-1].published_at, versions[-1].id) if len(rows) > PAGE else None
    return PackagePage(
        shown,
        0 if state is None else state.row_version,
        versions,
        older,
        tuple(each.version for each in installing),
        without_worker,
    )
