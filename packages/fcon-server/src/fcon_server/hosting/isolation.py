"""The isolation check: each step a worker needs to keep its package hosts apart, passed or not (host-isolation, decision 1).

`fcon worker --check-isolation` prints the steps, and a production worker runs the same ones when
it starts, so what the check says on a machine is what a worker does there. In order, stopping at
the first that fails: Linux; the worker is root; it holds the rights to switch user and group and
to hand a folder over (`KEPT_RIGHTS`); the pool's users exist, each its own; `FCON_WORKER_TASKS`
is at most the pool's size; the hosts' folders are the worker's alone; and a test host, started
as the pool's first user once that user is cleaned, says it runs as that user, in no other group,
with no capability and "no new privileges" (`fcon_sdk.boundary.lockdown`). Each failed step says
what was found and what to do.
"""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from fcon_sdk.boundary.lockdown import CAP_CHOWN, CAP_SETGID, CAP_SETUID, HostLimits, held_capabilities
from fcon_server.hosting.users import (
    HOSTS_FOLDER,
    PoolError,
    PoolUser,
    clean,
    find_pool_users,
    last_line,
    make_folders,
    run_as,
)

KEPT_RIGHTS = frozenset({CAP_SETUID, CAP_SETGID, CAP_CHOWN})  # switch a host's user and group; hand it its folder
_RIGHT_NAMES = {CAP_SETUID: "CAP_SETUID", CAP_SETGID: "CAP_SETGID", CAP_CHOWN: "CAP_CHOWN"}
TEST_HOST_TIME_LIMIT_S = 60.0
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
    """The rights: switching user and group, and handing a folder over."""
    held = held_capabilities()
    missing = [number for number in _RIGHT_NAMES if number not in held]
    if missing:
        names = ", ".join(_RIGHT_NAMES[number] for number in missing)
        return Step(
            "rights",
            False,
            f"the worker lacks {names}",
            "Give the worker's container cap_add CAP_SETUID, CAP_SETGID and CAP_CHOWN, as deploy/compose.yaml does.",
        )
    return Step("rights", True, "the worker holds CAP_SETUID, CAP_SETGID and CAP_CHOWN")


def _pool_users(machine: _Machine) -> Step:
    """The pool's users: as many as FCON_HOST_USERS says, each its own."""
    if machine.pool_size is None:
        return Step("pool users", False, "FCON_HOST_USERS is not set: this is not the product's image", _IMAGE)
    try:
        machine.users = find_pool_users(machine.pool_size, machine.base)
    except PoolError as err:
        return Step("pool users", False, str(err), _IMAGE)
    return Step("pool users", True, f"{machine.users[0].name} to {machine.users[-1].name}")


def _tasks_at_once(machine: _Machine) -> Step:
    """At most one task at once per pool user: each running host has one of its own."""
    size = len(machine.users)
    if machine.tasks_at_once > size:
        return Step(
            "tasks at once",
            False,
            f"FCON_WORKER_TASKS is {machine.tasks_at_once}, more than the pool's {size} users",
            f"Set FCON_WORKER_TASKS to {size} or fewer.",
        )
    return Step("tasks at once", True, f"{machine.tasks_at_once}, at most {size}")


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


_STEPS: tuple[Callable[[_Machine], Step], ...] = (
    _linux,
    _root,
    _rights,
    _pool_users,
    _tasks_at_once,
    _folders,
    _test_host,
)


def check_isolation(
    pool_size: int | None, tasks_at_once: int, limits: HostLimits, base: Path = HOSTS_FOLDER
) -> Checked:
    """Runs the steps, in order, until one fails: whether this machine lets a worker keep its hosts apart.

    `pool_size` is FCON_HOST_USERS (None when unset: a developer's machine), `tasks_at_once`
    FCON_WORKER_TASKS, `limits` a host's limits, which the test host sets on itself.
    """
    machine = _Machine(pool_size, tasks_at_once, limits, base)
    steps: list[Step] = []
    for step in _STEPS:
        steps.append(step(machine))
        if not steps[-1].passed:
            break
    return Checked(tuple(steps), machine.users)
