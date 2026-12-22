"""A worker's hosting of installed versions from the registry (package-switch, design decisions 2 and 3; ADR 0045 point 4).

Every `REFRESH_EVERY_S` the supervisor's thread calls `RegistryHosting.refresh`. It reads its
tenant's versions to host (`hostable_versions`: switched on, the target of a switch in progress,
or still used by unfinished work), builds each one's environment into the worker's cache
(`environments`, #67's code; a build marks it used, so the cache keeps it), and gives the pool the
versions it hosts now, each folder given to `fcon worker --package` winning over a registry
version of the same name and number. A switch's target is hosted only once this worker has
*started* it: its environment built, its code loaded by the load check, and a host of it started
in a free or freed slot; the worker then takes the switch live (`fcon_server.registry.going_live`).
A start that fails is counted on the package's state row with its error, and this worker waits
1, 2, 4, 8, then 10 minutes before its next try of that version, while it stays the target. One `fcon.worker` line per start,
failed start, and version that can't be hosted.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fcon_server.hosting.users import NoFreeUserError
from fcon_server.registry.going_live import count_failed_start, take_live
from fcon_server.registry.install_refusals import InstallRefusedError
from fcon_server.registry.storage import PostgresStorage
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store
from fcon_server.worker.environments import build_environment
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import HostedCode
from fcon_server.worker.installs import Installer, Loader, version_files
from fcon_server.worker.load_check import Crashed
from fcon_server.worker.pool import HostPool, NoFreeSlotError

log = logging.getLogger("fcon.worker")

REFRESH_EVERY_S = 10.0  # as often as the heartbeat: a switch waits at most this long for a worker to see it
_FIRST_WAIT_S = 60.0  # #64 round 2: each worker's own back-off, 1, 2, 4 ... minutes
_LONGEST_WAIT_S = 600.0  # ... at most 10


@dataclass(frozen=True)
class HostableVersion:
    """An installed version the worker's tenant needs hosted, and whether it is the target of a switch in progress."""

    package_id: UUID
    version_id: UUID
    package: str
    version: str
    checksum: str
    contract: int
    is_target: bool

    @property
    def hosted(self) -> Hosted:
        """The version as the pool and the heartbeat name it."""
        return Hosted(self.package, self.version)

    @property
    def module(self) -> str:
        """The package's module: its name with `_` for `-`, as `fcon new` lays it out."""
        return self.package.replace("-", "_")


@dataclass(frozen=True)
class VersionSource:
    """What the hosting asks of the registry: the versions to host, a version's environment, and its writes on a switch."""

    versions: Callable[[], Sequence[HostableVersion]]
    site_of: Callable[[HostableVersion], Path]
    take_live: Callable[[HostableVersion], bool]
    count_failed: Callable[[HostableVersion, str], int | None]


# The tenant's installed versions switched on, the target of a switch in progress, or of a task not
# ended of a flow of its package.
_HOSTABLE = """
    SELECT version.package_id, version.id AS version_id, package.name AS package, version.version,
        version.checksum, version.contract,
        coalesce(state.state = 'switching' AND state.target_version_id = version.id, false) AS is_target
    FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    LEFT JOIN fcon.package_state AS state ON state.tenant_id = %(tenant_id)s AND state.package_id = version.package_id
    WHERE version.tenant_id = %(tenant_id)s AND package.tenant_id = %(tenant_id)s AND version.installed_at IS NOT NULL
        AND (
            state.live_version_id = version.id
            OR (state.state = 'switching' AND state.target_version_id = version.id)
            OR EXISTS (
                SELECT FROM fcon.task AS task
                JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
                WHERE task.tenant_id = %(tenant_id)s AND flow.tenant_id = %(tenant_id)s
                    AND flow.package = package.name AND task.package_version = version.version
                    AND task.state IN ('queued', 'claimed', 'waiting')
            )
        )
    ORDER BY package.name, version.version
"""


def hostable_versions(store: Store, context: Context) -> list[HostableVersion]:
    """The installed versions the tenant needs hosted: switched on, a switch's target, or used by unfinished work."""
    with store.transaction(context) as tx:
        return tx.fetch_all(HostableVersion, _HOSTABLE)


def registry_source(store: Store, context: Context, installer: Installer) -> VersionSource:
    """The registry of the worker's tenant (`context`), its environments built into `installer`'s cache."""

    def site_of(version: HostableVersion) -> Path:
        """The version's environment, built from the registry unless it is in the cache."""
        files = version_files(store, context, version.version_id)
        return build_environment(installer.cache, files, PostgresStorage(store, context), installer.machine)

    return VersionSource(
        versions=lambda: hostable_versions(store, context),
        site_of=site_of,
        take_live=lambda version: take_live(store, context, version.package_id, version.version_id),
        count_failed=lambda version, error: count_failed_start(
            store, context, version.package_id, version.version_id, error
        ),
    )


def wait_after(failures: int) -> float:
    """Seconds this worker waits before trying a target again after its `failures`-th failed start: 1, 2, 4 ... 10 minutes."""
    return min(_FIRST_WAIT_S * 2 ** (failures - 1), _LONGEST_WAIT_S)


class _StartFailedError(Exception):
    """A start of a target that failed, with the error the state row keeps."""


class RegistryHosting:
    """The registry's versions one worker hosts, kept in its pool beside its folders; the supervisor's thread refreshes it.

    `folders` are the versions given to `fcon worker --package`; `load` is the load check
    (`fcon_server.worker.load_check`, a test's own); `clock` counts the back-off's seconds.
    """

    def __init__(  # noqa: PLR0913  # the registry, the tenant, the pool, the folders, and the two a test replaces
        self,
        source: VersionSource,
        tenant_id: str,
        pool: HostPool,
        folders: Mapping[Hosted, HostedCode],
        *,
        load: Loader,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._tenant_id = tenant_id
        self._pool = pool
        self._folders = folders
        self._load = load
        self._clock = clock
        self._failures: dict[UUID, tuple[int, float]] = {}  # a target's failed starts here, and when to try again
        # The targets this worker started itself (loaded, a host started): only these are taken live from the
        # pool, not a version it holds only for unfinished work, whose code it never loaded.
        self._started_here: set[UUID] = set()

    def refresh(self) -> None:
        """Hosts the versions the registry needs hosted now; starts a switch's target when its wait is over.

        A store error leaves the versions hosted as they were, until the next refresh. The wait of a
        version no longer a target is forgotten, so a switch restarted after it failed
        (`fcon switch --restart`) is tried at once.
        """
        try:
            versions = self._source.versions()
        except StoreError as err:
            log.warning("the versions to host were not read, tried again in %.0f s: %s", REFRESH_EVERY_S, err)
            return
        targets = {version.version_id for version in versions if version.is_target}
        self._failures = {version_id: wait for version_id, wait in self._failures.items() if version_id in targets}
        self._started_here &= targets
        code = dict(self._folders)
        for version in versions:
            folder = self._folders.get(version.hosted)
            if folder is not None:  # the folder wins; a target given as one is started from it, then taken live
                if version.is_target:
                    self._target_code(version, folder)
                continue
            found = self._target_code(version) if version.is_target else self._code(version)
            if found is None and version.is_target and version.version_id not in self._started_here:
                # Going back to a version this worker holds for unfinished work: that work keeps running
                # while the switch to it waits to try again.
                found = self._pool.code_of.get(version.hosted)
            if found is not None:
                code[version.hosted] = found
        self._pool.replace_code(code)

    def _code(self, version: HostableVersion) -> HostedCode | None:
        """The version's code from its environment; None, logged, when its environment can't be built."""
        try:
            site = self._source.site_of(version)
        except (InstallRefusedError, StoreError, OSError) as err:
            log.warning("can't host %s %s: %s", version.package, version.version, err)
            return None
        return HostedCode(version.hosted, site, version.module, version.contract)

    def _target_code(self, version: HostableVersion, folder: HostedCode | None = None) -> HostedCode | None:
        """The target's code once this worker has started it, from `folder` if given, and taken it live; None until then."""
        started_here = version.version_id in self._started_here and version.hosted in self._pool.code_of
        if started_here:  # the row changed before it went live
            try:
                self._take_live(version)
            except StoreError as err:
                log.warning("can't host %s %s now: %s", version.package, version.version, err)
                return None
            return self._pool.code_of[version.hosted]
        failures, try_at = self._failures.get(version.version_id, (0, 0.0))
        if self._clock() < try_at:
            return None
        try:
            code = self._started(version) if folder is None else self._started_from(folder)
            self._started_here.add(version.version_id)
            self._take_live(version)
        except _StartFailedError as err:
            self._count_failed(version, failures, str(err))
            return None
        except StoreError as err:
            self._count_failed(version, failures, f"the switch could not be taken live: {err}")
            return None
        self._failures.pop(version.version_id, None)
        return code

    def _take_live(self, version: HostableVersion) -> None:
        """Takes the switch to `version` live, logged; a store error is raised."""
        took = self._source.take_live(version)
        log.info(
            "started %s %s: %s",
            version.package,
            version.version,
            "switched on" if took else "taken live by another worker, or no longer the target",
        )

    def _count_failed(self, version: HostableVersion, failures: int, error: str) -> None:
        """Counts a failed start on the state row and waits before this worker's next try; a store error is logged."""
        self._failures[version.version_id] = (failures + 1, self._clock() + wait_after(failures + 1))
        try:
            counted = self._source.count_failed(version, error)
        except StoreError as err:
            log.warning("can't host %s %s now: %s", version.package, version.version, err)
            return
        log.warning(
            "a start of %s %s failed (%s of the switch's, so far): %s", version.package, version.version, counted, error
        )

    def _started(self, version: HostableVersion) -> HostedCode:
        """Builds the target's environment, loads its code and starts a host of it; raises `_StartFailedError`."""
        try:
            site = self._source.site_of(version)
            loaded = self._load(site, version.module, version.package, version.version)
            if isinstance(loaded, Crashed):
                raise _StartFailedError(f"its code crashed when it was imported: {loaded.why}")
            code = HostedCode(version.hosted, site, version.module, version.contract)
            self._pool.start_idle(self._tenant_id, code)
        except InstallRefusedError as err:
            raise _StartFailedError(err.problem) from None
        except (NoFreeSlotError, NoFreeUserError, StoreError, OSError) as err:
            raise _StartFailedError(str(err)) from None
        return code

    def _started_from(self, folder: HostedCode) -> HostedCode:
        """Starts a host of a `--package` folder, its code checked when the worker started; raises `_StartFailedError`."""
        try:
            self._pool.start_idle(self._tenant_id, folder)
        except (NoFreeSlotError, NoFreeUserError, OSError) as err:
            raise _StartFailedError(str(err)) from None
        return folder
