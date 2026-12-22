"""The isolation check: each step a worker needs to keep its package hosts apart, passed or not (host-isolation, decision 1).

`fcon worker --check-isolation` prints the steps, and a production worker runs the same ones when
it starts, so what the check says on a machine is what a worker does there. In order, stopping at
the first that fails: Linux; the worker is root; it holds the rights to switch user and group, to
hand a folder over and to kill a pool user's processes (`KEPT_RIGHTS`); the pool's users exist,
each its own; `FCON_WORKER_TASKS` is at most the pool's size; the hosts' folders are the worker's
alone; a test host, started as the pool's first user once that user is cleaned, says it runs as
that user, in no other group, with no capability and "no new privileges"
(`fcon_sdk.boundary.lockdown`); and that user lists the worker's cache of environments, which
every host reads its code from. Each failed step says what was found and what to do.

`prepare_hosts` is a worker's start (decisions 2 and 5): with no pool (FCON_HOST_USERS unset) its
hosts run as itself, as on a developer's machine; with one, it refuses more tasks at once than
pool users, then runs its hosts unisolated when told to (FCON_HOSTS_UNISOLATED), else runs the
steps, refusing to start at the first that fails, and once all pass opens the environments
already in its cache to every host, drops every right but `KEPT_RIGHTS` and runs each host as a
pool user.
"""

import json
import logging
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from fcon_sdk.boundary.lockdown import (
    CAP_CHOWN,
    CAP_KILL,
    CAP_SETGID,
    CAP_SETUID,
    HostLimits,
    held_capabilities,
    keep_only,
)
from fcon_server.hosting.process import HostSetup
from fcon_server.hosting.users import (
    HOSTS_FOLDER,
    HostUsers,
    PoolError,
    PoolUser,
    clean,
    find_pool_users,
    last_line,
    make_folders,
    run_as,
)
from fcon_server.worker.environments import READABLE

_log = logging.getLogger("fcon.worker")
# Switch a host's user and group; hand it its folder; kill its user's processes.
KEPT_RIGHTS = frozenset({CAP_SETUID, CAP_SETGID, CAP_CHOWN, CAP_KILL})
_RIGHT_NAMES = {CAP_SETUID: "CAP_SETUID", CAP_SETGID: "CAP_SETGID", CAP_CHOWN: "CAP_CHOWN", CAP_KILL: "CAP_KILL"}
_RIGHTS_SAID = "CAP_SETUID, CAP_SETGID, CAP_CHOWN and CAP_KILL"
TEST_HOST_TIME_LIMIT_S = 60.0
_LIST = "import os, sys; os.listdir(sys.argv[1])"  # a pool user's look at the cache
_IMAGE = "Run the worker from the product's image, which makes the pool's users and sets FCON_HOST_USERS."


@dataclass(frozen=True)
class Step:
    """One step of the check: its name, whether it passed, what was found, and what to do when it failed."""

    name: str
    passed: bool
    found: str
    fix: str = ""


@dataclass(frozen=True)
class Checked:
    """The steps run, in order, the last the one that failed if any; and the pool's users found."""

    steps: tuple[Step, ...]
    users: tuple[PoolUser, ...]

    @property
    def failed(self) -> Step | None:
        """The step that failed, or None when every step passed."""
        last = self.steps[-1] if self.steps else None
        return last if last is not None and not last.passed else None


@dataclass
class _Machine:
    """What the check is asked about, and the pool's users once found."""

    pool_size: int | None
    tasks_at_once: int
    limits: HostLimits
    base: Path
    cache: Path
    users: tuple[PoolUser, ...] = field(default=())


def _platform() -> str:
    """The platform this process runs on, as `sys.platform` names it."""
    return sys.platform


def _linux(_machine: _Machine) -> Step:
    """Linux: the kernel's users, capabilities and "no new privileges" are what keep hosts apart."""
    platform = _platform()
    if platform != "linux":
        return Step("Linux", False, f"this machine runs {platform}", "Run the worker on Linux, in the product's image.")
    return Step("Linux", True, "this machine runs Linux")


def _root(_machine: _Machine) -> Step:
    """Root: only root may start a process as another user."""
    euid = os.geteuid()
    if euid != 0:
        return Step(
            "root",
            False,
            f"the worker runs as uid {euid}, not root",
            'Run the worker\'s container as root (user: "0:0"), as deploy/compose.yaml does.',
        )
    return Step("root", True, "the worker runs as root")


def _rights(_machine: _Machine) -> Step:
    """The rights: switching user and group, handing a folder over, and killing a pool user's processes."""
    held = held_capabilities()
    missing = [number for number in _RIGHT_NAMES if number not in held]
    if missing:
        names = ", ".join(_RIGHT_NAMES[number] for number in missing)
        return Step(
            "rights",
            False,
            f"the worker lacks {names}",
            f"Give the worker's container cap_add {_RIGHTS_SAID}, as deploy/compose.yaml does.",
        )
    return Step("rights", True, f"the worker holds {_RIGHTS_SAID}")


def _pool_users(machine: _Machine) -> Step:
    """The pool's users: as many as FCON_HOST_USERS says, each its own."""
    if machine.pool_size is None:
        return Step("pool users", False, "FCON_HOST_USERS is not set: this is not the product's image", _IMAGE)
    try:
        machine.users = find_pool_users(machine.pool_size, machine.base)
    except PoolError as err:
        return Step("pool users", False, str(err), _IMAGE)
    return Step("pool users", True, f"{machine.users[0].name} to {machine.users[-1].name}")


def _tasks_step(tasks_at_once: int, size: int) -> Step:
    """At most one task at once per pool user: each running host has one of its own."""
    if tasks_at_once > size:
        return Step(
            "tasks at once",
            False,
            f"FCON_WORKER_TASKS is {tasks_at_once}, more than the pool's {size} users",
            f"Set FCON_WORKER_TASKS to {size} or fewer.",
        )
    return Step("tasks at once", True, f"{tasks_at_once}, at most {size}")


def _tasks_at_once(machine: _Machine) -> Step:
    """The tasks at once against the pool's users found."""
    return _tasks_step(machine.tasks_at_once, len(machine.users))


def _folders(machine: _Machine) -> Step:
    """The hosts' folders: a base of root's no one else can write to, a folder in it handed to each user."""
    try:
        make_folders(machine.users, machine.base)
    except (PoolError, OSError) as err:
        return Step(
            "folders",
            False,
            str(err),
            f"Give the worker {HOSTS_FOLDER}, root's, mode 0755, as the image and deploy/compose.yaml do.",
        )
    return Step("folders", True, f"one for each pool user in {machine.base}")


_TEST_HOST_FIX = (
    "The machine or its container runtime refuses what a host needs (a security module such as "
    "AppArmor or SELinux, or a runtime without user switching); allow it there."
)


def _test_host(machine: _Machine) -> Step:
    """A test host as the pool's first user, once cleaned: its user, its groups, no capability, no new privileges."""
    user = machine.users[0]
    why = clean(user)
    if why is not None:
        return Step("test host", False, f"cleaning {user.name} failed: {why}", _TEST_HOST_FIX)
    try:
        arguments = ["-m", "fcon_sdk.boundary.lockdown", *machine.limits.arguments()]
        ran = run_as(user, arguments, time_limit_s=TEST_HOST_TIME_LIMIT_S)
    except OSError as err:
        return Step("test host", False, f"the test host could not start: {err}", _TEST_HOST_FIX)
    if ran.exit is None:
        return Step(
            "test host", False, f"the test host did not end within {TEST_HOST_TIME_LIMIT_S:g} s", _TEST_HOST_FIX
        )
    if ran.exit != 0:
        return Step("test host", False, f"the test host failed: {last_line(ran.err)}", _TEST_HOST_FIX)
    problem = _apart(user, ran.out)
    if problem is not None:
        return Step("test host", False, problem, _TEST_HOST_FIX)
    return Step("test host", True, f"ran as {user.name} with no capability and no new privileges")


def _apart(user: PoolUser, answer: bytes) -> str | None:
    """What the test host's answer shows it was not kept apart by, or None when it was."""
    try:
        seen = json.loads(answer)
        uid, groups, capabilities, locked = seen["uid"], seen["groups"], seen["capabilities"], seen["no_new_privileges"]
    except ValueError, KeyError, TypeError:
        return "the test host's answer was not understood"
    if uid != user.uid:
        return f"the test host ran as uid {uid}, not {user.name}"
    if groups not in ([], [user.gid]):
        return f"the test host kept the groups {groups}"
    if capabilities:
        return f"the test host still held capabilities {capabilities}"
    if locked is not True:
        return "the test host could gain privileges: no new privileges was not set"
    return None


_CACHE_FIX = (
    "Set FCON_WORKER_CACHE to a folder of the worker's that every pool user can enter and read "
    "(it and the folders above it mode 0755), or leave it unset for /var/cache/fcon/environments, "
    "which the image makes."
)


def _cache(machine: _Machine) -> Step:
    """The cache: the pool's first user lists the environments every host imports its code from."""
    user = machine.users[0]
    ran = run_as(user, ["-c", _LIST, str(machine.cache)], time_limit_s=TEST_HOST_TIME_LIMIT_S)
    if ran.exit is None:
        found = f"{user.name}'s look at the environments did not end within {TEST_HOST_TIME_LIMIT_S:g} s"
        return Step("cache", False, found, _CACHE_FIX)
    if ran.exit != 0:
        return Step("cache", False, f"{user.name} can't read the environments: {last_line(ran.err)}", _CACHE_FIX)
    return Step("cache", True, f"{user.name} can read the environments in {machine.cache}")


_STEPS: tuple[Callable[[_Machine], Step], ...] = (
    _linux,
    _root,
    _rights,
    _pool_users,
    _tasks_at_once,
    _folders,
    _test_host,
    _cache,
)


def check_isolation(
    pool_size: int | None, tasks_at_once: int, limits: HostLimits, *, cache: Path, base: Path = HOSTS_FOLDER
) -> Checked:
    """Runs the steps, in order, until one fails: whether this machine lets a worker keep its hosts apart.

    `pool_size` is FCON_HOST_USERS (None when unset: a developer's machine), `tasks_at_once`
    FCON_WORKER_TASKS, `limits` a host's limits, which the test host sets on itself, `cache`
    FCON_WORKER_CACHE, which a pool user must be able to read.
    """
    machine = _Machine(pool_size, tasks_at_once, limits, base, cache)
    steps: list[Step] = []
    for step in _STEPS:
        steps.append(step(machine))
        if not steps[-1].passed:
            break
    return Checked(tuple(steps), machine.users)


class IsolationRefusedError(Exception):
    """A production worker can't keep its hosts apart, and was not told to run them unisolated: it does not start."""

    def __init__(self, step: Step) -> None:
        super().__init__(f"{step.name}: {step.found}")
        self.step = step


def _threads_running() -> int:
    """The threads of this process running now."""
    return threading.active_count()


def _open_environments(cache: Path) -> None:
    """Opens each environment folder already in `cache` to every host (`READABLE`): an earlier worker may have kept it to itself.

    A link is never followed; a folder that can't be opened (another user's) is logged and left.
    """
    for folder in cache.iterdir() if cache.is_dir() else ():
        if folder.is_dir() and not folder.is_symlink():
            try:
                folder.chmod(READABLE)
            except OSError as err:
                _log.warning("the environment %s stays closed to package hosts: %s", folder.name, err)


def prepare_hosts(
    pool_size: int | None, *, unisolated: bool, tasks_at_once: int, limits: HostLimits, cache: Path
) -> HostSetup:
    """How this worker runs its hosts, decided once as it starts; raises `IsolationRefusedError` naming the step that failed.

    `pool_size` is FCON_HOST_USERS, `unisolated` FCON_HOSTS_UNISOLATED, `tasks_at_once`
    FCON_WORKER_TASKS, `limits` each host's, `cache` FCON_WORKER_CACHE. Running isolated, the
    worker first opens the environments already in its cache to every host, then drops every right
    but `KEPT_RIGHTS`, which it must do before it starts any thread: `capset` changes the calling
    thread alone.
    """
    if pool_size is None:
        _log.info("package hosts run as this worker's user: no pool of host users (a developer's machine)")
        return HostSetup("development", None, limits)
    too_many = _tasks_step(tasks_at_once, pool_size)
    if not too_many.passed:
        raise IsolationRefusedError(too_many)
    if unisolated:
        _log.warning(
            "package hosts run unisolated (FCON_HOSTS_UNISOLATED): package code can read the worker's database password"
        )
        return HostSetup("unisolated", None, limits)
    checked = check_isolation(pool_size, tasks_at_once, limits, cache=cache)
    if checked.failed is not None:
        raise IsolationRefusedError(checked.failed)
    _open_environments(cache)
    assert _threads_running() == 1, "a worker drops its rights with one thread only: capset acts per thread"  # noqa: S101
    keep_only(KEPT_RIGHTS)
    _log.info("package hosts run isolated, each as one of %s to %s", checked.users[0].name, checked.users[-1].name)
    return HostSetup("isolated", HostUsers(checked.users), limits)
