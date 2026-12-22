"""The pool of host users: who they are, their folders, a process run as one, and cleaning one (host-isolation, decisions 3 and 4).

The image makes the users `fcon-host-1` to `fcon-host-N`, each with a group of its own, and says
N in `FCON_HOST_USERS`. A production worker finds them (`find_pool_users`), and gives each a
folder of its own under `HOSTS_FOLDER`, owned by the user and root's group (`make_folders`), so
the worker, with no right to read others' files, can still start a host in it. `run_as` starts a
short process as a pool user: with no other group, its files private by default, its home and
temporary folder its own, and nothing of the server's in its environment. `clean` cleans a user
(`fcon_server.hosting.cleaning`): the worker kills its leftover processes itself
(`stop_processes`, with `CAP_KILL`), then a process run as the user empties its folder.
`HostUsers` gives each host a free user for its life, cleaned first, and takes it back cleaned; a
user that can't be cleaned, or whose processes outlive the worker's kill, goes out of service:
it is never given out again.
"""

import logging
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from fcon_server.hosting.cleaning import (
    FOLDER_MODE,
    POOL_PREFIX,
    TEMPORARY,
    CleaningError,
    kill_leftovers,
)

if sys.platform != "win32":  # pragma: no branch  # POSIX's user database: the pool is Linux's
    import pwd

_log = logging.getLogger("fcon.hosting")
HOSTS_FOLDER = Path("/var/lib/fcon/hosts")  # root's, 0755: one folder per pool user in it (the image)
ROOT = 0  # who must own the hosts' base folder: the worker's own user, root
PRIVATE_FILES = 0o077  # the umask of a pool user's processes: what they make is theirs alone
CLEAN_TIME_LIMIT_S = 60.0
# What a pool user's process keeps of the worker's environment: what Python needs to start, nothing that holds a secret.
_KEPT = ("PATH", "LANG", "LC_ALL", "LC_CTYPE")
_LAST_ERROR = 500  # characters of a failed process's last error line said


class PoolError(Exception):
    """The pool's users or folders are not as the image makes them: what is wrong, in a sentence."""


@dataclass(frozen=True)
class PoolUser:
    """A user of the pool: its name, its user and group ids, and its folder (its host's working and temporary folders)."""

    name: str
    uid: int
    gid: int
    folder: Path


@dataclass(frozen=True)
class Ran:
    """How a process run as a pool user ended: its exit status (None when it did not end in time), its output and errors."""

    exit: int | None
    out: bytes
    err: bytes


def find_pool_users(count: int, base: Path = HOSTS_FOLDER) -> tuple[PoolUser, ...]:
    """The pool's users `fcon-host-1` to `fcon-host-<count>`, each with its folder in `base`.

    Raises `PoolError` for a user that is missing, is root or in root's group, or shares a user
    or group id with another: each must be its own.
    """
    found: list[PoolUser] = []
    for number in range(1, count + 1):
        name = f"{POOL_PREFIX}{number}"
        try:
            entry = pwd.getpwnam(name)
        except KeyError:
            raise PoolError(f"there is no user {name}: the pool is {POOL_PREFIX}1 to {POOL_PREFIX}{count}") from None
        if entry.pw_uid == ROOT:
            raise PoolError(f"{name} is root")
        if entry.pw_gid == ROOT:
            raise PoolError(f"{name} is in root's group")
        if any(entry.pw_uid == other.uid or entry.pw_gid == other.gid for other in found):
            raise PoolError(f"{name} shares a user or group id with another pool user")
        found.append(PoolUser(name, entry.pw_uid, entry.pw_gid, base / name))
    return tuple(found)


def _check_base(base: Path) -> None:
    """Raises `PoolError` unless `base` is a folder of root's that no one else can write to."""
    try:
        found = base.lstat()
    except FileNotFoundError:
        raise PoolError(f"{base} does not exist") from None
    if not stat.S_ISDIR(found.st_mode):
        raise PoolError(f"{base} is not a folder")
    if found.st_uid != ROOT:
        raise PoolError(f"{base} is not root's")
    if found.st_mode & 0o022:
        raise PoolError(f"{base}: others can write to it")


def make_folders(users: Sequence[PoolUser], base: Path = HOSTS_FOLDER) -> None:
    """Makes each pool user's folder in `base`, at `FOLDER_MODE`, and hands it to the user and root's group.

    A folder still the worker's (new, or left so) gets its mode first: once handed over, only its
    owner may change it, which its cleaning does. Raises `PoolError` for a `base` others could
    change, or a user's folder that is not a folder.
    """
    _check_base(base)
    for user in users:
        try:
            found = user.folder.lstat()
        except FileNotFoundError:
            user.folder.mkdir()
            found = user.folder.lstat()
        if not stat.S_ISDIR(found.st_mode):
            raise PoolError(f"{user.folder} is not a folder")
        if found.st_uid == os.geteuid():
            user.folder.chmod(FOLDER_MODE)
        os.chown(user.folder, user.uid, ROOT, follow_symlinks=False)


def pool_environment(parent: Mapping[str, str], user: PoolUser) -> dict[str, str]:
    """The environment of a pool user's process: what Python needs from `parent`, and its home and temporary folder its own."""
    kept = {name: parent[name] for name in _KEPT if name in parent}
    return kept | {"HOME": str(user.folder), "TMPDIR": str(user.folder / TEMPORARY)}


def run_as(
    user: PoolUser, arguments: Sequence[str], *, cwd: Path | None = None, time_limit_s: float = CLEAN_TIME_LIMIT_S
) -> Ran:
    """Runs `python -I <arguments>` on the worker's own Python as `user`, in its folder (or `cwd`), and says how it ended.

    It has no other group, private files by default and a session of its own. One still running
    after `time_limit_s` is left, waited for on a thread of its own so it never stays a zombie;
    its user's next cleaning kills it.
    """
    process = subprocess.Popen(  # noqa: S603 - this Python, the product's own module, as a pool user
        [sys.executable, "-I", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=pool_environment(os.environ, user),
        cwd=user.folder if cwd is None else cwd,
        user=user.uid,
        group=user.gid,
        extra_groups=[],
        umask=PRIVATE_FILES,
        start_new_session=True,
    )
    try:
        out, err = process.communicate(timeout=time_limit_s)
    except subprocess.TimeoutExpired:
        threading.Thread(target=process.wait, name=f"fcon-wait-{user.name}", daemon=True).start()
        return Ran(None, b"", b"")
    return Ran(process.returncode, out, err)


def last_line(errors: bytes) -> str:
    """The last line a process wrote to its errors, cut to `_LAST_ERROR` characters; "" when it wrote none."""
    lines = errors.decode(errors="replace").strip().splitlines()
    return lines[-1][:_LAST_ERROR] if lines else ""


def stop_processes(user: PoolUser) -> str | None:
    """Kills every process of `user`, by the worker itself (`CAP_KILL`), until none is left: None when none is, else why not.

    The worker's own kill, not a process run as the user: such a process could be stopped or
    killed by the very processes it should end (design decision 5).
    """
    try:
        kill_leftovers(user.uid)
    except CleaningError as err:
        return str(err)
    return None


def clean(user: PoolUser) -> str | None:
    """Cleans `user`: the worker kills its processes, then a process run as itself empties its folder; None when clean, else why not."""
    why = stop_processes(user)
    if why is not None:
        return why
    ran = run_as(
        user, ["-m", "fcon_server.hosting.cleaning", str(user.folder)], cwd=Path("/"), time_limit_s=CLEAN_TIME_LIMIT_S
    )
    if ran.exit is None:
        return f"it did not end within {CLEAN_TIME_LIMIT_S:g} s"
    if ran.exit != 0:
        return last_line(ran.err).removeprefix("cleaning: ") or f"it ended with {ran.exit}"
    return None


class NoFreeUserError(OSError):
    """Every pool user is taken by a running host, and no idle host could be stopped to free one.

    A system error, as a process that could not start is: an install's load check is tried again,
    a switch's start is a failed start.
    """

    def __init__(self) -> None:
        super().__init__("every host user is taken")


class HostUsers:
    """The pool's users a worker gives its hosts, one each for the host's life (host-isolation, decision 4).

    A user is cleaned (`clean`) before it is given to a host, and again once its host has ended; a
    host is stopped by the worker's kill of its user's processes (`stop`). A user that can't be
    cleaned, or whose processes outlive the kill, goes out of service: logged, never given out
    again. With every user taken, `take` asks `make_room` (the worker's pool of hosts stops an
    idle host, which gives its user back) once. The worker's threads share it; a user's cleanings
    and kills run one at a time.
    """

    def __init__(
        self,
        users: Sequence[PoolUser],
        clean: Callable[[PoolUser], str | None] = clean,
        stop: Callable[[PoolUser], str | None] = stop_processes,
    ) -> None:
        self._free = list(users)
        self._clean = clean
        self._stop = stop
        self._out_of_service: set[str] = set()
        self._lock = threading.Lock()
        # One cleaning or kill of a user at a time: a stop from a time limit can race its host's close.
        self._cleaning = {user.name: threading.Lock() for user in users}
        self.make_room: Callable[[], bool] = lambda: False

    def _cleaned(self, user: PoolUser) -> bool:
        """Whether `user` was cleaned, and is in service; when not, logs that it is not given out again."""
        with self._cleaning[user.name]:
            return self._cleaned_alone(user)

    def _cleaned_alone(self, user: PoolUser) -> bool:
        """`_cleaned`, with no other cleaning or kill of `user` running."""
        with self._lock:
            if user.name in self._out_of_service:
                return False
        why = self._clean(user)
        if why is not None:
            self._put_out_of_service(user)
            _log.error("pool user %s is not given to another host: it could not be cleaned: %s", user.name, why)
        return why is None

    def _put_out_of_service(self, user: PoolUser) -> None:
        """Marks `user` never to be given out again."""
        with self._lock:
            self._out_of_service.add(user.name)

    def _next_clean(self) -> PoolUser | None:
        """The next free user that is cleaned, taken; None when no free user is left."""
        while True:
            with self._lock:
                if not self._free:
                    return None
                user = self._free.pop(0)
            if self._cleaned(user):
                return user

    def take(self) -> PoolUser:
        """A free pool user, cleaned, for a new host. Raises `NoFreeUserError` when none is free, even after `make_room`."""
        user = self._next_clean()
        if user is None and self.make_room():
            user = self._next_clean()
        if user is None:
            raise NoFreeUserError
        return user

    def give_back(self, user: PoolUser) -> None:
        """Takes `user` back once its host has ended: cleaned, it is free again; not cleaned, it is never given out."""
        if self._cleaned(user):
            with self._lock:
                self._free.append(user)

    def stop(self, user: PoolUser) -> None:
        """Stops every process of `user`, its host's included, by the worker's own kill; a user it fails on goes out of service, logged."""
        with self._cleaning[user.name]:
            why = self._stop(user)
        if why is not None:
            self._put_out_of_service(user)
            _log.error(
                "the processes of pool user %s were not all stopped: %s; it is not given to another host",
                user.name,
                why,
            )
