"""The worker's cache of environments, and its clean-up (package-install, design decision 8).

The cache (`FCON_WORKER_CACHE`, `default_cache` unless set) holds one folder per package file,
named by its SHA-256 (`fcon_server.worker.environments`). `clean_cache` runs when the worker
starts and every `CLEAN_EVERY_S`: it asks the registry, in one statement across tenants
(`kept_environments`), which of its folders' versions are installed and which are needed by an
open install or an unfinished task, then removes each folder no one needs whose version is
installed nowhere or that was unused for `UNUSED_FOR`, and each temporary folder left building
for a day (a worker that died mid-build). One `fcon.worker` line per folder removed.
"""

import logging
import re
import secrets
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.environments import BUILDING, USED

log = logging.getLogger("fcon.worker")

UNUSED_FOR = timedelta(days=7)  # #67: an environment unused for 7 days goes
CLEAN_EVERY_S = 3600.0  # #67: at the worker's start and hourly
_LEFT_BUILDING_FOR = timedelta(days=1)
_CHECKSUM = re.compile(r"[0-9a-f]{64}")


POOL_CACHE = Path("/var/cache/fcon/environments")  # the image's: the worker's, 0755, read by every pool user


def default_cache(*, pooled: bool = False) -> Path:
    """The cache when `FCON_WORKER_CACHE` is unset: `POOL_CACHE` for a worker with a pool of host users, else `~/.cache/fcon/environments`.

    A pool user can't enter root's home, so a pool worker's hosts could not read a cache there
    (host-isolation).
    """
    return POOL_CACHE if pooled else Path.home() / ".cache" / "fcon" / "environments"


@dataclass(frozen=True)
class Kept:
    """What the registry says of a cached folder's version: installed in some tenant, needed by unfinished work."""

    is_installed: bool
    is_needed: bool


type KeptOf = Callable[[Sequence[str]], Mapping[str, Kept]]


def _changed_at(path: Path) -> datetime:
    """When `path` was last changed, in UTC."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


def _remove(folder: Path, why: str) -> bool:
    """Removes the folder, saying why in one log line; whether it was there to remove.

    It is first renamed to a temporary name (`BUILDING`), so a build never finds it half removed
    under its checksum; a removal cut short leaves a temporary folder, removed after a day. One
    already gone (another worker's clean-up) is not counted.
    """
    leaving = folder.with_name(f"{BUILDING}{secrets.token_hex(8)}")
    try:
        folder.rename(leaving)
    except FileNotFoundError:
        return False
    shutil.rmtree(leaving, ignore_errors=True)
    log.info("removed %s from the environments' cache: %s", folder.name, why)
    return True


def _is_unused(folder: Path, now: datetime) -> bool:
    """Whether the environment was last built or used `UNUSED_FOR` ago or more."""
    used = folder / USED
    return not used.exists() or now - _changed_at(used) >= UNUSED_FOR


def clean_cache(cache: Path, kept_of: KeptOf, now: datetime) -> int:
    """Removes from `cache` the environments no one needs and the folders left building; gives how many it removed.

    `kept_of` gives, for some checksums, what the registry says of their versions; a checksum it
    leaves out is installed nowhere and needed by nothing.
    """
    if not cache.is_dir():
        return 0
    removed = 0
    for left in cache.glob(f"{BUILDING}*"):
        if now - _changed_at(left) >= _LEFT_BUILDING_FOR:
            removed += _remove(left, "left building for a day")
    environments = [each for each in cache.iterdir() if each.is_dir() and _CHECKSUM.fullmatch(each.name)]
    if not environments:
        return removed
    kept = kept_of([each.name for each in environments])
    for folder in environments:
        found = kept.get(folder.name, Kept(is_installed=False, is_needed=False))
        if found.is_needed:
            continue
        if not found.is_installed:
            removed += _remove(folder, "its version is installed nowhere")
        elif _is_unused(folder, now):
            removed += _remove(folder, f"unused for {UNUSED_FOR.days} days")
    return removed


@dataclass(frozen=True)
class _KeptRow:
    """A cached folder's version in one tenant, as the registry gives it."""

    tenant_id: str
    checksum: str
    is_installed: bool
    is_needed: bool


def registry_kept(store: Store, context: Context) -> KeptOf:
    """`kept_of` for `clean_cache`: the registry asked across tenants in one statement (`kept_environments`)."""

    def kept_of(checksums: Sequence[str]) -> Mapping[str, Kept]:
        """What the registry says of the versions of `checksums`, in any tenant: installed or needed in one is enough."""
        with store.transaction(context) as tx:
            rows = tx.fetch_across_tenants(_KeptRow, "kept_environments", {"checksums": list(checksums)})
        kept: dict[str, Kept] = {}
        for row in rows:
            before = kept.get(row.checksum, Kept(is_installed=False, is_needed=False))
            kept[row.checksum] = Kept(before.is_installed or row.is_installed, before.is_needed or row.is_needed)
        return kept

    return kept_of
