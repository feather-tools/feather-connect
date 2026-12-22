"""Cleaning a pool user before its next host (host-isolation, decision 4): its processes killed, then its folder emptied.

The worker kills every process left under the user itself, with `CAP_KILL` (`kill_leftovers`,
called from `fcon_server.hosting.users`), so nothing of one host watches the next, and nothing
of it can stop or kill the cleaning. Then it runs `python -I -m fcon_server.hosting.cleaning
<folder>` as the pool user itself, never as root: refusing tracing first, it empties the user's
folder, so nothing one host planted there reaches the next, then makes its private temporary
folder. The kernel lets a user delete only what is its own. It refuses to run as a user outside
the pool. Standard library and the host's lockdown only: it starts before anything else of the
product, and is short.
"""

import os
import signal
import stat
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from fcon_sdk.boundary.lockdown import refuse_tracing

if (
    sys.platform != "win32"
):  # pragma: no branch  # POSIX's user database; the worker imports this module's names everywhere
    import pwd

POOL_PREFIX = "fcon-host-"  # the pool's users are fcon-host-1 to fcon-host-N (the image's Dockerfile)
TEMPORARY = "tmp"  # the host's temporary folder, inside its folder
FOLDER_MODE = 0o770  # the user's, and root's group's, so the worker can start a host in it (design decision 4)
_PRIVATE = 0o700
_ROUNDS = 100  # kills of the leftovers, `_PAUSE_S` apart, before the cleaning fails
_PAUSE_S = 0.01
_PROC = Path("/proc")


class CleaningError(Exception):
    """A pool user's leftovers could not all be killed: the user goes out of service."""


def leftover_processes(uid: int, proc: Path = _PROC, own: int | None = None) -> tuple[int, ...]:
    """The processes still alive under `uid`, by any of their user ids, other than `own` (this one), oldest first.

    A saved user id counts, since its process could switch back to it; an ended process (a
    zombie) does not, since its parent reaps it and it runs nothing.
    """
    own = os.getpid() if own is None else own
    found: list[int] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == own:
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:  # it ended while the folder was read
            continue
        fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
        if not fields.get("State", "").strip().startswith("Z") and str(uid) in fields.get("Uid", "").split():
            found.append(int(entry.name))
    return tuple(sorted(found))


def kill_leftovers(
    uid: int,
    *,
    find: Callable[[], tuple[int, ...]] | None = None,
    kill: Callable[[int, int], None] = os.kill,
    rounds: int = _ROUNDS,
    pause_s: float = _PAUSE_S,
) -> None:
    """Kills every process left under `uid` (as `find` finds them), round after round, until none is left: the worker's own kill.

    Raises `CleaningError` when some still run after `rounds`: a process that keeps starting
    others outruns the kills, so the user is not given out again.
    """
    find = find or (lambda: leftover_processes(uid))
    for _ in range(rounds):
        left = find()
        if not left:
            return
        for pid in left:
            try:
                kill(pid, signal.SIGKILL)
            except ProcessLookupError:  # it ended between the look and the kill: gone already
                continue
        time.sleep(pause_s)
    left = find()
    if left:
        raise CleaningError(f"{len(left)} process of uid {uid} still runs after {rounds} rounds of kills")


def _remove(path: Path) -> None:
    """Removes `path`: a link or file at once, a folder once it is opened to its owner and emptied; never follows a link.

    A path already gone is left so: another cleaning of the same user removed it first.
    """
    try:
        if path.is_symlink() or not path.is_dir():
            path.unlink()
            return
        path.chmod(_PRIVATE)  # a host may have locked its own folder; its owner opens it again
        for child in path.iterdir():
            _remove(child)
        path.rmdir()
    except FileNotFoundError:
        return


def empty_folder(folder: Path) -> None:
    """Empties the pool user's `folder`, sets it back to `FOLDER_MODE`, and makes its private temporary folder.

    A temporary folder already there (another cleaning's) is kept, made private; anything else
    there, a link included, is refused.
    """
    folder.chmod(FOLDER_MODE)
    for child in folder.iterdir():
        _remove(child)
    temporary = folder / TEMPORARY
    try:
        temporary.mkdir()
    except FileExistsError:
        if not stat.S_ISDIR(temporary.lstat().st_mode):
            raise
    temporary.chmod(_PRIVATE)


def _user_name(uid: int) -> str:
    """The name of the user `uid`, or "" when the user database has none."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return ""


def main(argv: Sequence[str]) -> int:
    """Empties this process's own pool user's folder `argv[0]`, once the worker has killed its processes: 0 when done, 1 when not, 2 outside the pool.

    It refuses tracing before anything else, so no process of the user could change it, had one
    outlived the worker's kill.
    """
    refuse_tracing()
    uid = os.getuid()
    if not _user_name(uid).startswith(POOL_PREFIX):
        print(
            f"cleaning: cleans only a pool user's own processes and folder ({POOL_PREFIX}N), not uid {uid}",
            file=sys.stderr,
        )
        return 2
    try:
        empty_folder(Path(argv[0]))
    except OSError as err:
        print(f"cleaning: could not clean uid {uid}: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - run by the worker as a pool user, in a process of its own
    sys.exit(main(sys.argv[1:]))
