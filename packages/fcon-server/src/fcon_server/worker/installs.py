"""A worker's run of the installs asked for (package-install, design decisions 2 to 4).

Any worker's supervisor, when it has room, claims the oldest open install of any tenant
(`claim_install`, the store's `install_claim`): queued, or claimed by a worker whose lease ran out;
each claim counts a try. It runs it on a thread of its own (`run_install`), in the request's
tenant: it reads the version's files from the registry (`fcon_server.registry.storage`), builds
the version's environment in its cache (`environments`) and runs the load check (`load_check`).
It then answers the request with what the check printed, or with the refusal of its own checks,
for the server to check and record (`fcon_server.registry.installing.finish_install`); it never
writes the catalog. A crash, or a system error such as a full disk, gives the request back to be
tried again; the third, or a claim past the third try (a worker that died mid-check), is answered
as a refusal naming the crash. Every write is fenced by the claim's row version: a request claimed
again meanwhile is left to its new worker. One `fcon.worker` line per install run.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.registry.storage import PostgresStorage
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import INSTALL_REQUEST
from fcon_server.store.transaction import Store
from fcon_server.worker.environments import LibraryWheel, Machine, VersionFiles, build_environment, this_machine
from fcon_server.worker.load_check import Crashed, load_check

log = logging.getLogger("fcon.worker")

LEASE = timedelta(minutes=15)  # building an environment and a 60-second load check fit well within it
MOST_TRIES = 3  # #64 level 3: a load check that crashes its process three times is refused
_FIX_A_CRASH = "Find what ends the process when the package's code is imported (fcon test), then publish a new version."

type Loader = Callable[[Path, str, str, str], bytes | Crashed]


@dataclass(frozen=True)
class ClaimedInstall:
    """An install request as its claim gives it: whose it is, the version, the tries so far, its row version."""

    tenant_id: str
    id: UUID
    version_id: UUID
    tries: int
    claim_token: UUID = field(repr=False)  # never in a log line
    row_version: int


@dataclass(frozen=True)
class Installer:
    """Where and how a worker installs: its cache of environments, its machine, and its load check (a test's own)."""

    cache: Path
    machine: Machine = field(default_factory=this_machine)
    load: Loader = load_check


@dataclass(frozen=True)
class _Version:
    """The version's package, number and checksum."""

    package: str
    version: str
    checksum: str


_VERSION = """
    SELECT package.name AS package, version.version, version.checksum
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND version.id = %(id)s
"""
_LIBRARIES = """
    SELECT library.name, library.version, library.filename, library.sha256
    FROM fcon.published_version_library AS link
    JOIN fcon.package_library AS library ON library.tenant_id = link.tenant_id AND library.sha256 = link.library_sha256
    WHERE link.tenant_id = %(tenant_id)s AND library.tenant_id = %(tenant_id)s AND link.version_id = %(id)s
    ORDER BY library.name, library.filename
"""


def claim_install(store: Store, context: Context) -> ClaimedInstall | None:
    """The oldest open install of any tenant, claimed; None when there is none or the database is out of reach."""
    params = {"claim_token": new_id(), "lease": LEASE, "now": store.clock.now(), "actor": context.actor}
    try:
        with store.transaction(context) as tx:
            claimed = tx.fetch_across_tenants(ClaimedInstall, "install_claim", params)
    except StoreError as err:
        log.warning("an install's claim failed, tried again later: %s", err)
        return None
    return claimed[0] if claimed else None


def version_files(store: Store, context: Context, version_id: UUID) -> VersionFiles:
    """The version's package file and the library wheels it links, as its environment is built from them."""
    with store.transaction(context) as tx:
        version = tx.fetch_one(_Version, _VERSION, {"id": version_id})
        libraries = tx.fetch_all(LibraryWheel, _LIBRARIES, {"id": version_id})
    assert version is not None  # noqa: S101 - a request's version is never removed (foreign key)
    return VersionFiles(version.package, version.version, version.checksum, tuple(libraries))


def _crashed_too_often(why: str) -> InstallRefusedError:
    """The refusal of a load check whose process crashed `MOST_TRIES` times."""
    return InstallRefusedError(
        "load",
        f"its process crashed {MOST_TRIES} times when its code was imported; the last time it was {why}",
        _FIX_A_CRASH,
    )


def _outcome(
    context: Context, store: Store, claimed: ClaimedInstall, installer: Installer
) -> bytes | Crashed | InstallRefusedError:
    """What the install comes to on this worker: the load check's output, a crash (a system error too) to try again, or a refusal."""
    if claimed.tries > MOST_TRIES:
        return _crashed_too_often("stopped with its worker")
    files = version_files(store, context, claimed.version_id)
    try:
        site = build_environment(installer.cache, files, PostgresStorage(store, context), installer.machine)
        loaded = installer.load(site, files.package.replace("-", "_"), files.package, files.version)
    except InstallRefusedError as refused:
        return refused
    except OSError as err:  # a full disk, a wheel with a file and a folder of one name: tried again, as a crash
        log.warning("install request %s: its environment's build or load check failed: %s", claimed.id, err)
        loaded = Crashed(f"stopped by an error of the worker's system ({err.strerror or type(err).__name__})")
    if isinstance(loaded, Crashed) and claimed.tries >= MOST_TRIES:
        return _crashed_too_often(loaded.why)
    return loaded


def _answer(
    store: Store, context: Context, claimed: ClaimedInstall, outcome: bytes | Crashed | InstallRefusedError
) -> None:
    """Writes the outcome on the request at its claim's row version: answered, or queued again after a crash."""
    released: dict[str, object] = {"claim_token": None, "lease_ends_at": None}
    if isinstance(outcome, Crashed):
        values = released | {"state": "queued"}
    elif isinstance(outcome, InstallRefusedError):
        refusal = {"refused_check": outcome.check, "refused_problem": outcome.problem, "refused_fix": outcome.fix}
        values = released | {"state": "answered"} | refusal
    else:
        values = released | {"state": "answered", "answer": outcome}
    with store.transaction(context) as tx:
        tx.update(INSTALL_REQUEST, {"id": claimed.id}, values, claimed.row_version)


def run_install(store: Store, context: Context, claimed: ClaimedInstall, installer: Installer) -> None:
    """Runs the claimed install in its tenant and answers it; a store error gives it up for its lease to run out."""
    in_tenant = replace(context, tenant_id=claimed.tenant_id)
    started = time.monotonic()
    try:
        outcome = _outcome(in_tenant, store, claimed, installer)
        _answer(store, in_tenant, claimed, outcome)
    except StoreError as err:
        log.warning("install request %s: given up: %s", claimed.id, err)
        return
    said = (
        f"crashed ({outcome.why}), to be tried again"
        if isinstance(outcome, Crashed)
        else f"refused by its {outcome.check} check: {outcome.problem}"
        if isinstance(outcome, InstallRefusedError)
        else "loaded, answered"
    )
    log.info(
        "tenant %s: install request %s, try %d: %s in %.1f s",
        claimed.tenant_id,
        claimed.id,
        claimed.tries,
        said,
        time.monotonic() - started,
    )
